"""Run against a disposable seeded database with SUPPORT_INTEGRATION=1."""
import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.skipif(os.getenv("SUPPORT_INTEGRATION") != "1", reason="requires isolated support schema")


def login(name):
    from app.support_main import app
    client = TestClient(app)
    response = client.post("/api/support/login", json={"username": name, "password": os.environ["SUPPORT_DEMO_PASSWORD"]})
    assert response.status_code == 200, response.text
    return client, response.json()


def test_role_scope_and_logout():
    traveler, _ = login("traveler")
    assert traveler.get("/api/support/ops/knowledge").status_code == 403
    assert traveler.get("/api/support/orders").json()
    traveler.post("/api/support/logout")
    assert traveler.get("/api/support/me").status_code == 401


def test_claim_receipts_and_retry():
    from app.database import db_cursor
    from app.support_tickets import open_ticket
    guest, actor = login("traveler")
    staff, _ = login("staff")
    colleague, _ = login("staff2")
    with db_cursor() as (_, cur):
        ticket_id = open_ticket(cur, actor["user_id"], "complaint", "房型不符", "实际入住普通房", None, {}, uuid4().hex)
    path = f"/api/support/tickets/{ticket_id}"
    assert staff.post(path + "/claim").is_success
    assert colleague.post(path + "/claim").status_code == 409
    other, _ = login("traveler2")
    assert other.get(path).status_code == 404
    for body in ("已上传订单号", "实际为普通房"):
        payload = {"body": body, "request_key": uuid4().hex}
        first = guest.post(path + "/messages", json=payload)
        assert first.status_code == 200, first.text
        assert guest.post(path + "/messages", json=payload).json()["id"] == first.json()["id"]
    ticket = staff.get(path).json()
    assert ticket["unread_count"] == 2
    assert len(ticket["messages"]) == 2
    assert staff.post(path + "/read", json={"ids":[ticket["messages"][0]["id"]]}).is_success
    guest, _ = login("traveler")
    messages = guest.get(path).json()["messages"]
    assert messages[0]["read_at"] and messages[1]["read_at"] is None
    assert staff.get(path).json()["unread_count"] == 1


def test_knowledge_publish_scope_and_flows():
    client, _ = login("operator")
    base = "/api/support/ops"
    marker = uuid4().hex[:8]
    for number in (71, 72):
        response = client.post(base + "/knowledge", json={"kind":"guide","title":"退订"+marker,"body":f"房型 {number} 的退订条款","source":"酒店条款","intent":"退改","published":True,"product_type":"hotel_room","product_id":number})
        assert response.is_success, response.text
    found = client.post(base + "/preview",json={"query":"退订"+marker,"product_type":"hotel_room","product_id":71}).json()
    assert found[0]["body"] == "房型 71 的退订条款"
    assert all(item["product_id"] != 72 for item in found)
    payload = {"title":"发票测试","trigger_text":"发票"+marker,"fields":[{"key":"title","label":"抬头"},{"key":"email","label":"邮箱"}],"kind":"invoice","published":True}
    assert client.post(base + "/flows", json=payload).is_success
    assert any(item["trigger_text"] == payload["trigger_text"] for item in client.get(base+"/flows").json())


def test_urgent_handoff_and_operations_overview():
    guest, _ = login("traveler")
    staff, _ = login("staff")
    operator, _ = login("operator")
    assert guest.get("/api/support/ops/overview").status_code == 403
    overview = operator.get("/api/support/ops/overview")
    assert overview.status_code == 200
    assert overview.json()["window_days"] == 7
    assert operator.get("/ready").json() == {"status": "ok", "database": "ok"}
    sid = guest.post("/api/support/sessions").json()["id"]
    response = guest.post(f"/api/support/sessions/{sid}/messages", json={
        "text": "我已经到酒店，前台说没有我的订单，不能入住", "request_key": uuid4().hex,
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert "紧急" in result["text"]
    tickets = staff.get("/api/support/tickets").json()
    urgent = next(row for row in tickets if row["id"] == result["ticket_id"])
    assert urgent["priority"] == "urgent"
    assert urgent["service_group"] == "hotel"
    assert tickets[0]["priority"] == "urgent" and tickets[0]["status"] == "open"
    assert staff.post(f"/api/support/tickets/{result['ticket_id']}/claim").status_code == 200
    detail = staff.get(f"/api/support/tickets/{result['ticket_id']}").json()
    assert detail["context"]["summary"]["traveler_request"] == "我已经到酒店，前台说没有我的订单，不能入住"


def test_knowledge_dates_versions_and_concurrent_edits():
    from datetime import timedelta
    from app.utils import local_now
    client, _ = login("operator")
    base = "/api/support/ops"
    marker = "限时早餐" + uuid4().hex[:8]
    now = local_now().replace(microsecond=0)
    payload = {"kind":"faq","title":marker,"body":"版本一早餐规则","source":"酒店合同",
               "intent":marker,"published":True,"valid_from":(now+timedelta(days=1)).isoformat(),
               "valid_until":(now+timedelta(days=2)).isoformat()}
    created = client.post(base+"/knowledge",json=payload).json()
    preview = lambda: client.post(base+"/preview",json={"query":marker}).json()
    assert not any(row["id"] == created["id"] for row in preview())
    payload.update(id=created["id"],version=created["version"],body="版本二早餐规则",
                   valid_from=(now-timedelta(days=1)).isoformat())
    updated = client.post(base+"/knowledge",json=payload)
    assert updated.status_code == 200 and updated.json()["version"] == 2
    assert any(row["id"] == created["id"] and row["body"] == "版本二早餐规则" for row in preview())
    assert client.post(base+"/knowledge",json=payload).status_code == 409
    history = client.get(base+f"/knowledge/{created['id']}/versions").json()
    assert [row["version"] for row in history] == [2,1]
    payload.update(version=2, valid_from=(now-timedelta(days=2)).isoformat(),valid_until=(now-timedelta(days=1)).isoformat())
    assert client.post(base+"/knowledge",json=payload).status_code == 200
    assert not any(row["id"] == created["id"] for row in preview())
    restored = client.post(base+f"/knowledge/{created['id']}/restore",json={"version":1,"current_version":3})
    assert restored.status_code == 200 and restored.json()["version"] == 4
    history = client.get(base+f"/knowledge/{created['id']}/versions").json()
    assert [row["version"] for row in history] == [4,3,2,1]


def test_traveler_order_list_is_owner_scoped_and_preserves_tasks(monkeypatch):
    from app import support_chat, support_queries
    from app.database import db_cursor
    guest, actor = login("traveler")
    _, other = login("traveler2")
    marker = uuid4().hex[:12].upper()
    numbers = {}
    with db_cursor() as (_, cur):
        for code, user in (("pending_payment", actor["user_id"]), ("paid", actor["user_id"]),
                           ("in_progress", actor["user_id"]), ("finished", actor["user_id"]),
                           ("cancelled", actor["user_id"]), ("paid", other["user_id"])):
            number = "ORD" + marker + str(len(numbers))
            cur.execute("""INSERT INTO orders(order_no,user_id,order_type_code,status_code,currency_code,
                           goods_amount,coupon_discount_amount,payable_amount,paid_amount,source_channel_code,created_at)
                           VALUES(%s,%s,'hotel_room',%s,'CNY',100,0,100,0,'app','2099-01-01')""",
                        (number,user,code))
            cur.execute("""INSERT INTO order_items(order_id,user_id,product_type_code,product_id,
                           product_name,sale_amount,status_code) VALUES(%s,%s,'hotel_room',1,'样本酒店',100,%s)""",
                        (cur.lastrowid,user,code if code != "in_progress" else "paid"))
            numbers[(code,user)] = number
    sid = guest.post("/api/support/sessions").json()["id"]
    def ask(text):
        response = guest.post(f"/api/support/sessions/{sid}/messages",
                              json={"text":text,"request_key":uuid4().hex})
        assert response.status_code == 200, response.text
        return response.json()
    def no_model(*args):
        raise AssertionError("本人订单列表应直接查询，不能依赖模型")
    original_interpret = support_chat.interpret
    monkeypatch.setattr(support_chat, "interpret", no_model)
    all_orders = ask("我有订单吗？")
    assert numbers[("paid",actor["user_id"])] in all_orders["text"]
    assert numbers[("paid",other["user_id"])] not in all_orders["text"]
    unfinished = ask("未完成订单")
    for status in ("pending_payment","paid","in_progress"):
        assert numbers[(status,actor["user_id"])] in unfinished["text"]
    for status in ("finished","cancelled"):
        assert numbers[(status,actor["user_id"])] not in unfinished["text"]
    unpaid = ask("待支付订单")
    assert numbers[("pending_payment",actor["user_id"])] in unpaid["text"]
    assert numbers[("paid",actor["user_id"])] not in unpaid["text"]
    assert "没有查到" in support_queries.order_list_answer(0,"unfinished")
    monkeypatch.setattr(support_chat, "interpret", original_interpret)
    started = ask("我要申请退款")
    assert started["state"]["active"]["kind"] == "refund"
    monkeypatch.setattr(support_chat, "interpret", no_model)
    result = ask("查询我的订单")
    assert result["state"]["active"]["kind"] == "refund"
    assert "继续退款申请" in result["text"]


def test_product_delete_and_human_requests_work_without_model(monkeypatch):
    from app import support_chat
    from app.database import fetch_all, fetch_one
    guest, actor = login("traveler")
    before = fetch_all("SELECT id,status_code FROM orders WHERE user_id=%s ORDER BY id", (actor["user_id"],))
    previous_tickets = fetch_one("SELECT COUNT(*) n FROM cs_tickets WHERE user_id=%s", (actor["user_id"],))["n"]
    sid = guest.post("/api/support/sessions").json()["id"]
    def no_model(*args):
        raise AssertionError("明确的操作不应依赖模型")
    monkeypatch.setattr(support_chat, "interpret", no_model)
    def ask(text):
        r=guest.post(f"/api/support/sessions/{sid}/messages",json={"text":text,"request_key":uuid4().hex})
        assert r.status_code == 200, r.text
        return r.json()
    products=ask("有什么产品")
    assert "酒店住宿" in products["text"] and "具体价格和库存" in products["text"]
    deletion=ask("删除这个订单")
    assert "无法删除订单记录" in deletion["text"] and "没有删除任何订单" in deletion["text"]
    assert fetch_all("SELECT id,status_code FROM orders WHERE user_id=%s ORDER BY id", (actor["user_id"],)) == before
    assert fetch_one("SELECT COUNT(*) n FROM cs_tickets WHERE user_id=%s", (actor["user_id"],))["n"] == previous_tickets
    human=ask("人工")
    assert human.get("ticket_id") and "已转人工客服" in human["text"]
    assert fetch_one("SELECT COUNT(*) n FROM cs_tickets WHERE user_id=%s", (actor["user_id"],))["n"] == previous_tickets + 1
