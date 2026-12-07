"""Regressions from the observed Chinese traveler conversation."""

import json
from contextlib import contextmanager

import pytest
from fastapi import HTTPException, Request

from app import support_chat
from app import support_queries as queries
from app.support_chat_graph import _detect, _fresh, classify, graph, initial_state, run_business, urgent_hotel_request, order_list_category, _order_input


@pytest.mark.parametrize("text,route", [("人工","handoff"), ("人工！","handoff"),
    ("有什么产品","product_overview"), ("有哪些旅游产品","product_overview"),
    ("删除这个订单","order_deletion_help"), ("请删掉订单 ORD123","order_deletion_help")])
def test_clear_requests_override_incorrect_model_intent(text, route):
    turn = {"text":text,"obj":{},"state":initial_state(),"semantic":{"intent":"order"}}
    assert _detect(turn)[0] == route


@pytest.mark.parametrize("text,route", [("取消订单", "order_cancellation_help"),
    ("撤销这笔订单", "order_cancellation_help"), ("怎么取消订单", "order_cancellation_help"),
    ("人工客服几点上班？", "human_hours")])
def test_explicit_questions_do_not_cancel_task_or_open_handoff(text, route):
    state = initial_state()
    state["active"] = _fresh("refund", "退款申请")
    state["active"]["slots"]["order_no"] = "ORD123"
    turn = {"text": text, "obj": {}, "state": state, "semantic": {"intent": "cancel"}}
    assert _detect(turn)[0] == route
    outcome = run_business({**turn, "route": route, "result": {}})
    assert outcome["state"]["active"]["slots"]["order_no"] == "ORD123"
    assert "没有" in outcome["answer"]


@pytest.mark.parametrize("text", ["travel", "train", "I love travelling"])
def test_english_words_are_not_order_numbers(text):
    assert _order_input(text, {}) == (None, None)


def test_invalid_date_prompts_user_without_crashing(monkeypatch):
    monkeypatch.setattr("app.support_ops.published_flows", lambda: [])
    turn = {"text": "查询2026-02-30行程", "obj": {}, "state": initial_state(),
            "semantic": {"intent": "itinerary"}, "owner": 2, "session_id": 1,
            "key": "bad-date", "token": "", "cur": object(), "history": []}
    result = graph.invoke(turn)
    assert "日期" in result["answer"]
    assert result["card"] is None


def test_product_overview_describes_only_present_categories(monkeypatch):
    monkeypatch.setattr(queries, "fetch_all", lambda *args: [
        {"kind":"hotel","n":1}, {"kind":"scenic","n":0}, {"kind":"train","n":2}])
    answer = queries.product_overview()
    assert "酒店住宿" in answer and "火车票" in answer
    assert "景区门票" not in answer
    assert "具体价格和库存" in answer


def test_delete_order_guidance_keeps_existing_task(monkeypatch):
    state = initial_state()
    state["active"] = _fresh("refund", "退款申请")
    state["active"]["waiting"] = "reason"
    result = run_business({"route":"order_deletion_help","state":state,"text":"删除这个订单",
                           "obj":{},"owner":2,"result":{}})
    assert "无法删除订单记录" in result["answer"]
    assert "没有删除任何订单" in result["answer"]
    assert result["state"]["active"]["kind"] == "refund"


@pytest.mark.parametrize("text,category", [("我有订单吗？","all"), ("查询我的订单","all"),
    ("未完成订单","unfinished"), ("我有哪些未完成的订单","unfinished"), ("待支付订单","unpaid"),
    ("我的订单能退款吗",None), ("取消订单",None), ("查询订单 ORD123",None)])
def test_order_list_language_does_not_intercept_actions(text, category):
    assert order_list_category(text,{}) == category


def test_coupon_question_returns_knowledge_without_creating_refund(monkeypatch):
    monkeypatch.setattr("app.support_ops.published_flows", lambda: [])
    monkeypatch.setattr("app.support_ops.lookup_knowledge", lambda *args: [{
        "body": "整单实付退款成功后返还优惠券。", "source": "售后规则", "title": "退券说明"
    }])
    state = initial_state()
    turn = {"text": "退款后优惠券什么时候退还？", "obj": {}, "state": state,
            "semantic": {}, "owner": 2, "session_id": 1, "key": "question",
            "token": "", "cur": object(), "history": []}
    result = graph.invoke(turn)
    assert "整单实付退款成功后返还优惠券" in result["answer"]
    assert "售后规则" in result["answer"]
    assert result["state"]["active"] is None
    assert _detect({**turn, "text": "我要申请退款", "state": initial_state()})[0] == "task"
    # Both configured providers have classified this policy question as a
    # refund; it must still be handled as a consultation.
    assert _detect({**turn, "text": "我想了解酒店的退款政策", "state": initial_state(),
                    "semantic": {"intent": "refund"}})[0] == "knowledge"
    assert _detect({**turn, "text": "我要申请退款", "state": initial_state(),
                    "semantic": {"intent": "refund"}})[0] == "task"


def test_unknown_order_does_not_leave_previous_order_in_query(monkeypatch):
    monkeypatch.setattr("app.support_ops.published_flows", lambda: [])
    monkeypatch.setattr(queries, "order_ref", lambda owner, order_no=None, order_id=None: None)
    state = initial_state()
    state["context"] = {"order_id": 1, "order_no": "ORD001"}
    turn = {"text": "查询订单 ORD999", "obj": {}, "state": state,
            "semantic": {}, "owner": 2, "session_id": 1, "key": "question",
            "token": "", "cur": object(), "history": []}
    result = graph.invoke(turn)
    active = result["state"]["active"]
    assert "未找到该订单" in result["answer"]
    assert active["waiting"] == "order_id"
    assert "order_id" not in active["slots"] and "order_no" not in active["slots"]
    assert result["state"]["context"]["order_no"] == "ORD001"


def test_on_site_hotel_failure_is_urgent_without_model():
    assert urgent_hotel_request("我已经到酒店，前台说没有我的订单，不能入住")
    assert not urgent_hotel_request("如果酒店不让入住怎么办？")
    assert not urgent_hotel_request("我还没到酒店，担心不能入住")
    turn = {"text": "我已经到酒店，前台说没有我的订单，不能入住", "obj": {},
            "state": initial_state(), "semantic": {"intent": "smalltalk"}}
    assert _detect(turn)[0] == "handoff"


def test_explicit_human_request_creates_context_ticket_without_order(monkeypatch):
    state = initial_state()
    state["active"] = _fresh("service", "售后工单", ticket_kind="service")
    state["active"]["waiting"] = "order_id"
    previous = [{"role": "user", "text": "推荐深圳宝安区100～200块一晚的酒店"}]
    created = {}

    def open_ticket(cur, owner, kind, title, description, order_id, context, request_key):
        created.update(kind=kind, order_id=order_id, context=context, key=request_key)
        return 42

    monkeypatch.setattr("app.support_tickets.open_ticket", open_ticket)
    for wording in ("转人工", "转人工客服"):
        route, _ = _detect({"text": wording, "obj": {}, "state": state, "semantic": {"intent": "continue"}})
        assert route == "handoff"
    outcome = run_business({"route": "handoff", "state": state, "text": "转人工客服", "obj": {},
                            "owner": 2, "session_id": 1, "key": "message-1", "cur": object(), "history": previous})
    assert outcome["result"]["ticket_id"] == 42
    assert "工单 #42" in outcome["answer"]
    assert created["kind"] == "service" and created["order_id"] is None
    assert created["context"]["history"] == previous
    assert state["active"] is None
    assert state["context"]["handoff_ticket_id"] == 42


def test_hotel_city_district_and_nightly_budget_override_old_city(monkeypatch):
    slots = {"city": 2197, "origin": 2197, "date": "2026-12-07", "check_out": "2026-12-09"}
    monkeypatch.setattr(queries, "_cities", lambda text: [(2, 1945, "深圳")])
    monkeypatch.setattr(queries, "fetch_one", lambda *args: None)
    monkeypatch.setattr(queries, "fetch_all", lambda *args: [{"area_name": "宝安区", "parent_id": 1945}])
    queries.extract_product("hotel", slots, "推荐深圳宝安区100～200块一晚的酒店", {})
    assert slots["city"] == 1945
    assert "destination" not in slots
    assert slots["district"] == "宝安区"
    assert slots["min_price"] == 100 and slots["max_price"] == 200
    assert slots["check_out"] == "2026-12-08"


def test_hotel_query_applies_all_requested_filters(monkeypatch):
    captured = {}

    def fetch_all(sql, params):
        captured.update(sql=sql, params=params)
        return []

    monkeypatch.setattr(queries, "fetch_all", fetch_all)
    answer = queries.product_answer("hotel", {"city": 1945, "district": "宝安区",
        "min_price": 100, "max_price": 200, "date": "2026-12-07", "check_out": "2026-12-08"})
    assert "p.address LIKE %s" in captured["sql"]
    assert "d.sale_price_amount>=%s" in captured["sql"]
    assert "d.sale_price_amount<=%s" in captured["sql"]
    assert ("%宝安区%", 100, 200) == captured["params"][3:6]
    assert "没有查到" in answer
    assert "宝安区" in answer and "100" in answer and "200" in answer


def test_hotel_location_followup_keeps_previous_query_constraints(monkeypatch):
    state = initial_state()
    state["context"]["last_product"] = {"kind": "hotel", "slots": {
        "city": 1945, "date": "2026-12-07", "check_out": "2026-12-08",
        "min_price": 100, "max_price": 200}}
    outcome = classify({"text": "我要宝安区的", "obj": {}, "state": state,
                        "semantic": {"intent": "hotel"}})
    assert outcome["state"]["active"]["slots"]["city"] == 1945
    assert outcome["state"]["active"]["slots"]["min_price"] == 100


def test_ai_endpoint_stops_after_human_takes_over(monkeypatch):
    ticket_status = {"value": "claimed"}

    class Cursor:
        sql = ""

        def execute(self, sql, params):
            self.sql = sql

        def fetchone(self):
            if "support_chat_sessions" in self.sql:
                return {"id": 1, "state": json.dumps({"active": None, "context": {"handoff_ticket_id": 42}})}
            return {"status": ticket_status["value"]}

    @contextmanager
    def cursor():
        yield None, Cursor()

    monkeypatch.setattr(support_chat, "db_cursor", cursor)
    calls = []

    def reply(*args):
        calls.append(args)
        return {"text": "AI 回复"}

    monkeypatch.setattr(support_chat, "reply_turn", reply)
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    with pytest.raises(HTTPException) as exc:
        support_chat.post_message(1, support_chat.Message(text="继续聊", request_key="one"), request,
                                  actor={"user_id": 2})
    assert exc.value.status_code == 409 and not calls
    ticket_status["value"] = "closed"
    assert support_chat.post_message(1, support_chat.Message(text="重新咨询", request_key="two"), request,
                                     actor={"user_id": 2})["text"] == "AI 回复"
    assert len(calls) == 1
