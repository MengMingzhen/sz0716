"""Cloud response composition, bounded retries and grounded business facts."""

import json
import os
from time import perf_counter

import httpx
from .support_privacy import redact_identifiers

PROVIDERS = (
    (
        "qwen",
        "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "DASHSCOPE_API_KEY",
        "QWEN_MODEL",
        "qwen-plus",
        3,
    ),
    (
        "deepseek",
        "https://api.deepseek.com/chat/completions",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_MODEL",
        "deepseek-chat",
        1,
    ),
)


INTENTS = {"hotel", "scenic", "flight", "train", "bus", "transfer", "order",
           "itinerary", "refund", "refund_status", "complaint", "service",
           "knowledge", "smalltalk", "continue", "ambiguous", "cancel"}


def retryable(exc):
    """Configuration/authentication errors will not improve on immediate retry."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return code >= 500 or code in (408, 409, 425, 429)
    return not isinstance(exc, (RuntimeError, ImportError))


def interpret(text, active):
    """Classify natural wording with one shared 3+1 provider budget."""
    if os.getenv("SUPPORT_MODEL_MODE", "cloud").strip().lower() == "local":
        return {}, [{"node": "intent_model", "provider": "local", "status": "ok", "ms": 0}]
    masked = redact_identifiers(text)
    events = []
    for provider in PROVIDERS:
        name, url, key_env, model_env, default_model, attempts = provider
        key = os.getenv(key_env)
        base = os.getenv("DASHSCOPE_BASE_URL" if name == "qwen" else "DEEPSEEK_BASE_URL")
        if base:
            url = base.rstrip("/") + "/chat/completions"
        for attempt in range(1, attempts + 1):
            start = perf_counter()
            try:
                if not key:
                    raise RuntimeError(key_env + " missing")
                response = httpx.post(url, headers={"Authorization": "Bearer " + key}, json={
                    "model": os.getenv(model_env) or default_model,
                    "messages": [
                        {"role": "system", "content": "你是旅游客服意图分类器。仅返回 JSON 对象：{\"intent\":字符串,\"refund_type\":\"full\"或\"partial\"或null}。intent 只能是 hotel/scenic/flight/train/bus/transfer/order/itinerary/refund/refund_status/complaint/service/knowledge/smalltalk/continue/ambiguous/cancel。用户只是补充当前任务信息时选 continue；明确提出新问题时选新意图。不要回答问题或执行操作。"},
                        {"role": "user", "content": json.dumps({"当前任务": active or "无", "消息": masked}, ensure_ascii=False)}],
                    "response_format": {"type": "json_object"}, "temperature": 0, "max_tokens": 80},
                    timeout=httpx.Timeout(10, connect=3))
                response.raise_for_status()
                parsed = json.loads(response.json()["choices"][0]["message"]["content"])
                if parsed.get("intent") not in INTENTS:
                    raise ValueError("意图不在允许列表")
                if parsed.get("refund_type") not in (None, "full", "partial"):
                    parsed["refund_type"] = None
                events.append({"node": "intent_model", "provider": name, "attempt": attempt,
                               "status": "ok", "ms": round((perf_counter()-start)*1000, 2)})
                return parsed, events
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, RuntimeError, ImportError) as exc:
                events.append({"node": "intent_model", "provider": name, "attempt": attempt,
                               "status": type(exc).__name__, "ms": round((perf_counter()-start)*1000, 2)})
                if not retryable(exc):
                    break
    return None, events


def cloud_reply(provider, draft):
    name, url, key_env, model_env, default_model, _ = provider
    key = os.getenv(key_env)
    if not key:
        raise RuntimeError(key_env + " missing")
    # Business facts, identity and payment details stay server-side. The model
    # composes the opening and the runtime substitutes the verified answer.
    task = draft.get("flow") or draft["route"]
    messages = [
        {
            "role": "system",
            "content": "你是旅游平台的中文客服。根据任务和步骤，写一句简短自然的中文过渡语，随后原样输出占位符 {{已核验答复}}。过渡语不得含数字、订单、价格、政策、承诺、外链或新的业务结论。过渡语可以省略。",
        },
        {
            "role": "user",
            "content": json.dumps(
                {"任务": task, "步骤": draft.get("waiting") or "答复"},
                ensure_ascii=False,
            ),
        },
    ]
    base = os.getenv("DASHSCOPE_BASE_URL" if name == "qwen" else "DEEPSEEK_BASE_URL")
    if base:
        url = base.rstrip("/") + "/chat/completions"
    response = httpx.post(
        url,
        headers={"Authorization": "Bearer " + key},
        json={
            "model": os.getenv(model_env) or default_model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": 120,
        },
        timeout=httpx.Timeout(10.0, connect=3),
    )
    response.raise_for_status()
    value = response.json()["choices"][0]["message"]["content"].strip()
    marker = "{{已核验答复}}"
    if value.count(marker) != 1:
        raise ValueError("模型返回格式不符")
    prefix, suffix = value.split(marker)
    if (
        suffix.strip()
        or len(prefix) > 70
        or any(c.isdigit() for c in prefix)
        or any(
            k in prefix
            for k in (
                "http",
                "批准",
                "到账",
                "成功",
                "已提交",
                "免费",
                "一定",
                "无需",
                "退款完成",
            )
        )
    ):
        return draft["text"]
    return prefix.strip() + "\n" + draft["text"] if prefix.strip() else draft["text"]


def compose(draft):
    if os.getenv("SUPPORT_MODEL_MODE", "cloud").strip().lower() == "local":
        return draft["text"], [
            {"node": "model", "provider": "local", "status": "ok", "ms": 0}
        ]
    events = []
    for provider in PROVIDERS:
        for attempt in range(1, provider[-1] + 1):
            start = perf_counter()
            should_retry = True
            try:
                reply = cloud_reply(provider, draft)
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                RuntimeError,
                ImportError,
            ) as exc:
                status = type(exc).__name__
                should_retry = retryable(exc)
                reply = None
            else:
                status = "ok"
            events.append(
                {
                    "node": "model",
                    "provider": provider[0],
                    "attempt": attempt,
                    "status": status,
                    "ms": round((perf_counter() - start) * 1000, 2),
                }
            )
            if reply:
                return reply, events
            if not should_retry:
                break
    return None, events
