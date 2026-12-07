from app import support_chat_models as models
from app.support_chat_graph import _detect, initial_state
from app.support_privacy import redact_identifiers


def test_sensitive_identifiers_are_redacted_before_model_and_gap():
    sample = "订单 ORD20261207 手机 13800138000 邮箱 test@example.com 身份证 11010519491231002X"
    cleaned = redact_identifiers(sample)
    for sensitive in ("ORD20261207", "13800138000", "test@example.com", "11010519491231002X"):
        assert sensitive not in cleaned
    assert all(marker in cleaned for marker in ("[订单号]", "[手机号]", "[邮箱]", "[证件号]"))
    assert redact_identifiers("travel 酒店咨询") == "travel 酒店咨询"


def test_gap_record_does_not_store_identifiers(monkeypatch):
    from app import support_ops
    recorded = []
    monkeypatch.setattr(support_ops, "execute", lambda sql, params: recorded.append(params[0]))
    support_ops.record_gap("请联系 13800138000，订单 ORD12345")
    assert recorded == ["请联系 [手机号]，订单 [订单号]"]


def test_primary_three_failures_then_backup(monkeypatch):
    monkeypatch.setenv("SUPPORT_MODEL_MODE", "cloud")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    calls = []

    class Response:
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": '{"intent":"refund","refund_type":"full"}'}}]}

    def post(url, **kwargs):
        calls.append(url)
        if "dashscope" in url:
            raise models.httpx.TimeoutException("temporary")
        return Response()

    monkeypatch.setattr(models.httpx, "post", post)
    parsed, trace = models.interpret("请把行程费用退还给我", None)
    assert parsed == {"intent": "refund", "refund_type": "full"}
    assert [e["provider"] for e in trace] == ["qwen"] * 3 + ["deepseek"]
    monkeypatch.setattr("app.support_ops.published_flows", lambda: [])
    route, task = _detect({"text": "请把行程费用退还给我", "obj": {}, "state": initial_state(), "semantic": parsed})
    assert route == "task" and task["kind"] == "refund"


def test_both_providers_fail_handoff(monkeypatch):
    monkeypatch.setenv("SUPPORT_MODEL_MODE", "cloud")
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    parsed, trace = models.interpret("随便问点什么", None)
    assert parsed is None
    assert [e["provider"] for e in trace] == ["qwen", "deepseek"]


def test_invalid_primary_credentials_skip_retries_and_try_backup(monkeypatch):
    monkeypatch.setenv("SUPPORT_MODEL_MODE", "cloud")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    def post(url, **kwargs):
        request = models.httpx.Request("POST", url)
        if "dashscope" in url:
            response = models.httpx.Response(401, request=request)
            raise models.httpx.HTTPStatusError("unauthorized", request=request, response=response)
        return models.httpx.Response(200,request=request,json={"choices":[{"message":{"content":'{"intent":"knowledge"}'}}]})
    monkeypatch.setattr(models.httpx, "post", post)
    result, trace = models.interpret("退款规则", None)
    assert result["intent"] == "knowledge"
    assert [event["provider"] for event in trace] == ["qwen", "deepseek"]


def test_reply_composition_uses_backup_after_authentication_failure(monkeypatch):
    monkeypatch.setenv("SUPPORT_MODEL_MODE", "cloud")
    def compose_reply(provider, draft):
        if provider[0] == "qwen":
            request = models.httpx.Request("POST", "https://example.test")
            response = models.httpx.Response(401, request=request)
            raise models.httpx.HTTPStatusError("unauthorized", request=request, response=response)
        return draft["text"]
    monkeypatch.setattr(models, "cloud_reply", compose_reply)
    result, trace = models.compose({"text": "已核实", "route": "knowledge"})
    assert result == "已核实"
    assert [event["provider"] for event in trace] == ["qwen", "deepseek"]


def test_missing_proxy_dependency_falls_back_instead_of_crashing(monkeypatch):
    monkeypatch.setenv("SUPPORT_MODEL_MODE", "cloud")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    def unavailable(*args, **kwargs):
        raise ImportError("missing proxy dependency")
    monkeypatch.setattr(models.httpx, "post", unavailable)
    result, trace = models.interpret("我有订单吗？", None)
    assert result is None
    assert [event["status"] for event in trace] == ["ImportError", "ImportError"]
