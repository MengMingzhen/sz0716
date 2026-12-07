"""Conversation graph. Only the confirmation branch may write traveler applications."""

from __future__ import annotations

import re
import secrets
from copy import deepcopy
from decimal import Decimal

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from . import support_queries as q


class Turn(TypedDict, total=False):
    owner: int
    session_id: int
    text: str
    obj: dict
    token: str
    key: str
    cur: object
    history: list
    state: dict
    route: str
    answer: str
    card: dict | None
    result: dict
    trace: list
    semantic: dict


def initial_state():
    return {"active": None, "stack": [], "context": {}}


def _fresh(kind, title, fields=None, ticket_kind=None):
    return {
        "kind": kind,
        "title": title,
        "slots": {},
        "waiting": None,
        "fields": fields or [],
        "ticket_kind": ticket_kind,
    }


def _finish(s):
    s["active"] = s["stack"].pop() if s["stack"] else None


def _resume(s, answer):
    task = s["active"]
    if task:
        answer += "\n继续" + task["title"] + "。" + task.get("prompt", "")
    return answer


def _next(t, waiting, prompt):
    t.update(waiting=waiting, prompt=prompt)
    return prompt


def _card(t, fields):
    token = secrets.token_urlsafe(24)
    t["token"] = token
    title = t["title"] + "确认"
    return {
        "type": "confirm",
        "title": title,
        "token": token,
        "fields": [{"label": k, "value": str(v)} for k, v in fields],
    }


def _order_input(text, obj):
    # Ordinary English words such as "travel" are not order numbers.
    match = re.search(r"(?<![A-Z0-9])(?:ORD|TR)(?=[A-Z0-9_-]*\d)[A-Z0-9_-]+", text, re.I)
    if obj.get("type") == "order":
        return obj.get("order_no"), obj.get("id")
    return (match[0].upper(), None) if match else (None, None)


def order_list_category(text, obj):
    """Recognize explicit list questions without interpreting an order action as a list."""
    if obj or _order_input(text, {}) != (None, None):
        return None
    bare = re.sub(r"[\s，,。！!？?]", "", text)
    pattern = (r"(?:我(?:的|有|有没有|有哪些|还有)?|(?:请|帮我|请帮我)?"
               r"(?:查|查看|查询|看看|显示|列出)(?:一下)?(?:我(?:的)?)?)?"
               r"(?:全部|所有|未完成的?|未支付的?|待支付的?|已完成的?|已取消的?)?"
               r"订单(?:列表|吗|呢|有哪些|还有吗|有吗)?")
    if not re.fullmatch(pattern, bare):
        return None
    if "未完成" in bare:
        return "unfinished"
    if "未支付" in bare or "待支付" in bare:
        return "unpaid"
    if "已完成" in bare:
        return "finished"
    if "已取消" in bare:
        return "cancelled"
    return "all"


def human_request(text):
    if human_hours_request(text):
        return False
    direct = re.fullmatch(r"(?:我要|我想要|我想找|找|转|联系|需要)?人工(?:呢|吧|谢谢|处理)?[。！!？?\s]*", text.strip())
    return bool(direct or re.search(r"转人工|人工客服|找人工|联系人工|人工服务", text)) and not bool(
        re.search(r"(?:不要|别|不用|无需)\s*(?:转|找|联系)?人工", text)
    )


def human_hours_request(text):
    return bool(re.search(r"人工(?:客服|服务)?", text)
                and re.search(r"几点|上班|下班|工作时间|服务时间|在线时间", text)
                and not re.search(r"(?:我要|请|帮我|转|接入|联系|找).{0,5}人工", text))


def order_cancellation_request(text):
    return bool(re.search(r"取消|撤销", text) and re.search(r"订单|这笔单", text)
                and not re.search(r"订单查询|订单搜索|订单列表|退款申请|退票申请|规则|政策|条件", text))


def product_overview_request(text, obj):
    if obj:
        return False
    bare = re.sub(r"[\s，,。！!？?]", "", text)
    return bool(re.fullmatch(r"(?:你们|平台|这里|现在)?(?:有|都有什么|有什么|有哪些|有什么样的|提供|卖)(?:哪些|什么|什么样的)?(?:旅游|旅行)?(?:产品|商品|服务)(?:吗|呢|有哪些)?", bare)
                or bare in ("产品有哪些", "旅游产品有哪些", "有哪些旅游产品", "你们卖什么"))


def order_deletion_request(text):
    return bool(re.search(r"删除|删掉|移除|清除", text) and re.search(r"订单|这笔|这个", text))


def urgent_hotel_request(text):
    """Recognize a narrow, on-site hotel check-in failure for human review."""
    if re.search(r"还没到|尚未到|没有到|未到|如果|假如|不需要人工|不要转人工", text):
        return False
    return bool(re.search(r"(?:已经|已|现在).{0,8}到.{0,8}酒店|酒店.{0,5}前台", text)
                and re.search(r"不能入住|无法入住|不让入住|无法办理入住|不能办理入住|查不到订单|没有我的订单|找不到订单", text))


def _detect(t):
    from .support_ops import published_flows

    text, obj, state = t["text"], t["obj"], t["state"]
    active = state["active"]
    bare = text.strip(" 。！!?？").lower()
    if t.get("token") and not state.get("replace"):
        return "confirm", None
    if bare in (
        "取消",
        "算了",
        "取消申请",
        "取消这次申请",
        "不申请了",
        "取消办理",
        "cancel",
        "取消当前任务",
    ):
        return "cancel", None
    if human_request(text) or urgent_hotel_request(text):
        return "handoff", None
    if human_hours_request(text):
        return "human_hours", None
    if order_deletion_request(text):
        return "order_deletion_help", None
    if order_cancellation_request(text):
        return "order_cancellation_help", None
    if product_overview_request(text, obj):
        return "product_overview", None
    order_category = order_list_category(text, obj)
    if order_category:
        return "order_list", order_category
    # Policy questions must not become refund submissions even when a model
    # classifies them as "refund". Explicit actions remain on the task path.
    explicit_refund = re.search(r"(?:我要|帮我|申请|办理|提交).{0,6}(?:退款|退票)", text)
    coupon_question = (re.search(r"优惠券|代金券", text)
                       and re.search(r"什么时候|何时|多久|几天|是否|能否|会不会|会返|会退|返还吗|退还吗", text))
    refund_policy = (re.search(r"退款|退订|退改|退票", text)
                     and re.search(r"政策|规则|规定|条件|手续费", text))
    if not explicit_refund and (coupon_question or refund_policy):
        return "knowledge", None
    semantic = t.get("semantic") or {}
    intent = semantic.get("intent")
    if obj:
        intent = None
    if intent in ("service", "knowledge", "continue"):
        for configured in published_flows():
            triggers = re.split(r"[,，、|\n]", configured["trigger_text"])
            if any(word.strip() and word.strip() in text for word in triggers):
                intent = None
                break
    if intent == "cancel":
        return "cancel", None
    if intent in q.KINDS:
        return "task", _fresh(intent, q.KINDS[intent] + "查询")
    if intent in ("order", "itinerary", "refund", "complaint", "service"):
        if active and active["kind"] == intent:
            return "continue", None
        titles = {"order": "订单查询", "itinerary": "行程查询", "refund": "退款申请",
                  "complaint": "投诉", "service": "售后工单"}
        return "task", _fresh(intent, titles[intent], ticket_kind=intent if intent in ("complaint", "service") else None)
    if intent in ("refund_status", "knowledge", "smalltalk", "ambiguous"):
        return intent, None
    if intent == "continue" and active:
        return "continue", None
    if state.get("replace"):
        return "replace", None
    if active and bare in ("确认", "确认提交", "提交", "confirm"):
        return "missing_token", None
    if active and re.search(r"修改|改成|改为|重选|重新选择", text):
        return "edit", None
    if active and active.get("waiting") in ("reason", "description") and not re.search(
        r"^(?:我要|帮我|请帮我|查|查询|看看|转人工|投诉|取消)", bare
    ):
        return "continue", None
    if re.fullmatch(
        r"(你好[呀啊]?|您好|嗨|谢谢[你您]?|hello|hi|再见|早上好|聊天|讲个笑话|今天天气怎么样)",
        bare,
        re.I,
    ):
        return "smalltalk", None
    if bare in ("帮我处理下", "帮我处理一下", "帮我", "帮忙", "处理一下", "有个问题"):
        return "ambiguous", None
    for name, (triggers, _) in q.EXTRA_QUERIES.items():
        if any(k in text for k in triggers):
            return "extension", name

    policy = bool(
        re.search(
            r"政策|规定|退订条件|退改|取消条件|须知|规则|指南|可以退吗|能退吗|怎么退|如何退",
            text,
        )
    )
    if policy:
        return "knowledge", None
    flows = published_flows()
    candidates = []
    for flow in flows:
        words = re.split(r"[,，、|\n]", flow["trigger_text"])
        if any(word.strip() and word.strip() in text for word in words):
            candidates.append(
                _fresh(
                    "flow:" + str(flow["id"]),
                    flow["title"],
                    flow["fields"],
                    flow["kind"],
                )
            )
    if re.search(r"投诉|complain", text, re.I):
        candidates.append(_fresh("complaint", "投诉", ticket_kind="complaint"))
    if re.search(r"退款|退票|refund", text, re.I) and not (
        active
        and active["kind"] == "refund"
        and active["waiting"] in ("reason", "amount", "refund_type")
    ):
        if re.search("进度|状态|到[账帐]|查一下退款|查退款", text):
            return "refund_status", None
        candidates.append(_fresh("refund", "退款申请"))
    if re.search(r"售后|转人工|人工客服|提交工单", text) and not candidates:
        candidates.append(_fresh("service", "售后工单", ticket_kind="service"))
    # An order number alone fills the current order slot. An explicit lookup can interrupt it.
    lookup = bool(
        re.search(
            r"(?:查|看看|看下).{0,8}订单|订单.{0,8}(?:多少|金额|实付|支付|状态|详情|入住|行程)|多少钱|哪天入住",
            text,
        )
    )
    if lookup and active and active["kind"] in q.KINDS and "订单" not in text:
        lookup = False
    if lookup and (
        "订单" in text
        or "实付" in text
        or "哪天入住" in text
        or (active and state["context"].get("order_id") and "多少钱" in text)
    ):
        candidates.append(_fresh("order", "订单查询"))
    itinerary = re.search(r"安排|行程|itinerary", text, re.I) and not (
        "订单" in text or candidates
    )
    if itinerary:
        candidates.append(_fresh("itinerary", "行程查询"))
    if len(candidates) > 1:
        return "multiple", [c["title"] for c in candidates]
    if candidates:
        return "task", candidates[0]
    ref = _order_input(text, obj)
    if any(ref):
        return ("continue", None) if active else ("task", _fresh("order", "订单查询"))
    if obj.get("type") == "refund_item":
        return "continue", None
    kind = obj.get("kind") if obj.get("type") == "product" else q.product_kind(text)
    if kind in q.KINDS and (
        not active
        or active["waiting"] not in ("reason", "description")
        or obj.get("type") == "product"
    ):
        return "task", _fresh(kind, q.KINDS[kind] + "查询")
    if active:
        return "continue", None
    prior = state["context"].get("last_product")
    if prior and re.search(
        "这家|这个产品|它的|设施|房价|座位|舱位|价格呢|开放时间|退房时间", text
    ):
        task = _fresh(prior["kind"], q.KINDS[prior["kind"]] + "查询")
        task["slots"] = dict(prior["slots"])
        return "task", task
    if re.search(r"订单|order", text, re.I):
        return "task", _fresh("order", "订单查询")
    return "knowledge", None


def classify(t):
    from time import perf_counter

    start = perf_counter()
    route, detail = _detect(t)
    s = t["state"]
    if route == "task":
        active = s["active"]
        if not active or active["kind"] != detail["kind"]:
            if active:
                s["stack"].append(active)
            s["active"] = detail
            prior = s["context"].get("last_product") or {}
            if (detail["kind"] in q.KINDS and prior.get("kind") == detail["kind"]
                    and q.product_kind(t["text"]) is None
                    and re.search(r"^(?:我要|只看|就要|换成|改成)", t["text"].strip())):
                detail["slots"].update(prior["slots"])
            if detail["kind"] in q.KINDS and s["context"].get("date"):
                detail["slots"].setdefault("date", s["context"]["date"])
            if detail["kind"] in ("order", "refund", "service", "complaint") or detail[
                "kind"
            ].startswith("flow:"):
                detail["slots"].update(
                    {
                        k: s["context"][k]
                        for k in ("order_id", "order_no")
                        if k in s["context"]
                    }
                )
    return {
        "route": route,
        "state": s,
        "result": {"detail": detail} if route in ("multiple", "extension", "order_list") else {},
        "trace": [
            {
                "node": "intent",
                "route": route,
                "flow": s["active"]["kind"] if s["active"] else None,
                "ms": round((perf_counter() - start) * 1000, 2),
            }
        ],
    }


def _bind_order(t, task, allow_replace=False):
    state, owner, text, obj = t["state"], t["owner"], t["text"], t["obj"]
    number, oid = _order_input(text, obj)
    if not (number or oid):
        return None
    ref = q.order_ref(owner, number, oid)
    if not ref:
        # An explicit lookup must not silently keep the previously viewed
        # order as the target after an invalid or unauthorized reference.
        if task["kind"] == "order":
            task["slots"].pop("order_id", None)
            task["slots"].pop("order_no", None)
            _next(task, "order_id", "请提供本人订单号。")
        return "在您的账户下未找到该订单。请核对 ORD 订单号。"
    if number and oid and ref["id"] != oid:
        return "卡片的订单号与编号不一致，请重新选择订单卡片。"
    previous = task["slots"].get("order_id")
    if previous and previous != ref["id"] and not allow_replace:
        state["replace"] = ref
        return f"当前任务关联 {task['slots']['order_no']}，新订单为 {ref['order_no']}。请回复“使用新订单”或“保留原订单”。"
    if previous != ref["id"]:
        for key in ("item_id", "name", "remaining", "amount", "refund_type"):
            task["slots"].pop(key, None)
        task.pop("token", None)
    for dest in (task["slots"], state["context"]):
        dest.update(order_id=ref["id"], order_no=ref["order_no"])
    return None


def _edit(task, text):
    slots = task["slots"]
    options = [
        ("原因", "reason"),
        ("金额", "amount"),
        ("类型", "refund_type"),
        ("明细", "item_id"),
        ("描述", "description"),
    ]
    options.extend((f["label"], f["key"]) for f in task["fields"])
    key = next((key for label, key in options if label in text), None)
    if not key or key not in slots:
        return "请说明需要修改的已填字段，例如“修改退款原因”。"
    slots.pop(key, None)
    if key in ("refund_type", "item_id"):
        slots.pop("amount", None)
    if key == "amount":
        slots["refund_type"] = "partial"
    task.pop("token", None)
    task["waiting"] = None
    return None


def _flow(t, task, text):
    slots = task["slots"]
    fields = task["fields"] or [{"key": "description", "label": "问题描述"}]
    waiting = task["waiting"]
    for field in fields:
        key, label = field["key"], field["label"]
        if key in ("order_id", "order_no") or key in slots:
            continue
        email = key == "email" or "邮箱" in label
        if email:
            match = re.search(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", text, re.I)
        else:
            match = re.search(
                re.escape(label) + r"(?:是|为|叫|[:：])\s*([^，。；;\n]+)", text
            )
        if match:
            slots[key] = match[0] if email else match[1].strip()
        elif (
            waiting == key
            and text
            and not email
            and not any(_order_input(text, t["obj"]))
        ):
            slots[key] = text
    for field in fields:
        if not slots.get(field["key"]):
            label = field["label"]
            return _next(task, field["key"], f"请提供{label}。"), None
    facts = [
        ("订单", slots["order_no"]),
        *(
            (f["label"], slots[f["key"]])
            for f in fields
            if f["key"] not in ("order_no", "order_id")
        ),
    ]
    return _next(task, "confirmation", "请核对后点击确认提交。"), _card(task, facts)


def _refund(t, task, text):
    from .support_refunds import quote

    s = task["slots"]
    options = [r for r in quote(t["owner"], s["order_id"]) if r["remaining"] > 0]
    if not options:
        _finish(t["state"])
        return _resume(t["state"], "该订单当前没有可申请退款的明细。"), None
    selected = s.get("item_id")
    if t["obj"].get("type") == "refund_item":
        selected = t["obj"]["id"]
    elif task["waiting"] == "item_id":
        hit = re.fullmatch(r"(?:明细\s*#?\s*)?(\d+)", text)
        if hit:
            selected = int(hit[1])
        else:
            index = re.search("第([一二三四五六七八九1-9])", text)
            if index:
                ch = index[1]
                pos = int(ch) - 1 if ch.isdigit() else "一二三四五六七八九".index(ch)
                selected = options[pos]["item_id"] if pos < len(options) else None
    elif len(options) == 1:
        selected = options[0]["item_id"]
    row = next((r for r in options if r["item_id"] == selected), None)
    if not row:
        return _next(task, "item_id", "请选择要退款的订单明细。"), {
            "type": "items",
            "title": "可退明细",
            "items": options,
        }
    s.update(item_id=row["item_id"], name=row["name"], remaining=str(row["remaining"]))
    reason = re.search(r"(?:原因[为是：:]|因为)([^，。；\n]+)", text)
    if reason:
        s["reason"] = reason[1].strip()
    elif task["waiting"] == "reason" and text and not any(_order_input(text, t["obj"])):
        s["reason"] = text
    if not s.get("reason"):
        return _next(task, "reason", "请说明退款原因。"), None
    if re.search("全部|全额|full", text, re.I):
        s["refund_type"] = "full"
    elif re.search("指定|部分|partial", text, re.I):
        s["refund_type"] = "partial"
    elif (t.get("semantic") or {}).get("refund_type") in ("full", "partial"):
        s["refund_type"] = t["semantic"]["refund_type"]
    if not s.get("refund_type"):
        return _next(
            task, "refund_type", "请选择退款类型：退该明细全部剩余金额，或退指定金额。"
        ), None
    if s["refund_type"] == "full":
        s["amount"] = s["remaining"]
    else:
        amount = (
            re.search(r"(?<![\d.])-?\d+(?:\.\d+)?", text)
            if task["waiting"] in ("amount", "refund_type")
            else None
        )
        if amount:
            value = Decimal(amount[0])
            if (
                value > 0
                and value <= Decimal(s["remaining"])
                and value.as_tuple().exponent >= -2
            ):
                s["amount"] = str(value)
            else:
                s.pop("amount", None)
        if not s.get("amount"):
            return _next(
                task,
                "amount",
                f"请提供不超过 {s['remaining']} 元的正数金额，最多两位小数。",
            ), None
    line = next((item for item in q.order_lines(t["owner"], s["order_id"]) if item["id"] == s["item_id"]), None)
    policy = q.policy_for_item(line, "退款规则") if line else None
    fields = [
        ("订单", s["order_no"]),
        ("明细", s["name"]),
        ("明细编号", s["item_id"]),
        ("剩余可申请实付上限", s["remaining"] + " 元（最终金额需审核）"),
        ("退改依据", policy or "未找到适用规则，需人工核实，金额不代表已获批准。"),
        ("退款类型", "全部剩余" if s["refund_type"] == "full" else "指定金额"),
        ("申请金额", s["amount"] + " 元"),
        ("原因", s["reason"]),
        ("退券时机", "整单实付全部成功退款后返券一次，沿用原有效期。"),
    ]
    return _next(
        task, "confirmation", "请核对明细、金额和原因，再点击确认提交。"
    ), _card(task, fields)


def _ticket_context(t):
    s = t["state"]
    active = s["active"] or {}
    recent = " ".join(str(m.get("text", "")) for m in t.get("history", [])[-4:]) + " " + t["text"]
    kind = active.get("kind", "")
    if kind == "refund" or re.search(r"退款|退票|退费", recent):
        group = "refund"
    elif kind == "hotel" or re.search(r"酒店|入住|房型", recent):
        group = "hotel"
    elif kind in ("flight", "train", "bus", "transfer") or re.search(r"航班|机票|高铁|火车|接机", recent):
        group = "transport"
    else:
        group = "general"
    return {
        "session_id": t["session_id"],
        "history": t.get("history", []),
        "traveler_text": t["text"],
        "task": deepcopy(s["active"]),
        "facts": deepcopy(s["context"]),
        "next_step": "客服在原工单答复",
        "priority": "urgent" if urgent_hotel_request(t["text"]) else "normal",
        "service_group": group,
        "summary": {"traveler_request": t["text"], "active_task": active.get("title"),
                    "order_no": s["context"].get("order_no"),
                    "next_step": "核对原始对话与订单后处理"},
    }


def _confirm(t, task):
    from .support_refunds import create_application
    from .support_tickets import open_ticket

    if (
        not task
        or task["waiting"] != "confirmation"
        or not secrets.compare_digest(task.get("token", ""), t["token"])
    ):
        return "这张确认卡已失效，请使用当前任务最新的确认卡。", {}
    s = task["slots"]
    key = "chat:" + str(t["session_id"]) + ":" + task["token"]
    context = _ticket_context(t)
    if task["kind"] == "refund":
        result = create_application(
            t["cur"],
            t["owner"],
            s["order_id"],
            s["item_id"],
            Decimal(s["amount"]),
            s["reason"],
            s["refund_type"],
            key,
            context,
        )
        answer = f"退款申请 {result.get('refund_no') or result['refund_request_id']} 已受理，工单 #{result['ticket_id']}。退款待审核，审核期限为申请后 48 小时。"
    else:
        description = s.get("description") or "\n".join(
            f"{f['label']}：{s[f['key']]}" for f in task["fields"]
        )
        ticket = open_ticket(
            t["cur"],
            t["owner"],
            task["ticket_kind"],
            task["title"],
            description,
            s["order_id"],
            context,
            key,
        )
        result = {"ticket_id": ticket}
        answer = f"{task['title']}已提交，工单 #{ticket}。客服会通过原工单答复您。"
    _finish(t["state"])
    return _resume(t["state"], answer), result


def _knowledge(t):
    from .support_ops import lookup_knowledge, record_gap

    number, oid = _order_input(t["text"], t["obj"])
    context = t["state"]["context"]
    ref = q.order_ref(t["owner"], number, oid) if number or oid else None
    if (number or oid) and not ref:
        return "在您的账户下未找到该订单，请核对订单号。"
    use_scope = ref or (
        context.get("order_id") and re.search("这|该|订单|房型|退订|退改", t["text"])
    )
    if use_scope:
        order_id = ref["id"] if ref else context["order_id"]
        lines = q.order_lines(t["owner"], order_id)
        relevant = [i for i in lines if i["product_name"] in t["text"]] or lines
        if ref:
            context.update(order_id=ref["id"], order_no=ref["order_no"])
        answers = []
        for i in relevant:
            rows = lookup_knowledge(t["text"], i["product_type_code"], i["product_id"])
            exact = next(
                (r for r in rows if r.get("product_id") == i["product_id"]), None
            )
            business = q.policy_for_item(i, t["text"]) if not exact else None
            entry = exact or (rows[0] if rows and not business else None)
            answer = None
            if entry:
                answer = f"{i['product_name']}：{entry['body']}\n依据：{entry['source']} · {entry['title']}"
            elif business:
                answer = business
            if answer and answer not in answers:
                answers.append(answer)
        if answers:
            return "\n".join(answers)
    else:
        rows = lookup_knowledge(t["text"])
        if rows:
            r = rows[0]
            return f"{r['body']}\n依据：{r['source']} · {r['title']}"
    record_gap(t["text"])
    return "目前没有找到足以确认这个问题的依据。已记录原问题供运营补充，您也可以申请人工客服。"


def run_business(t):
    route = t["route"]
    state = t["state"]
    task = state["active"]
    text = t["text"]
    obj = t["obj"]
    result = {}
    card = None
    if route == "confirm":
        answer, result = _confirm(t, task)
    elif route == "handoff":
        from .support_tickets import open_ticket

        context = _ticket_context(t)
        ticket = open_ticket(t["cur"], t["owner"], "service", "人工客服接续",
                             "旅客请求人工客服接续", state["context"].get("order_id"),
                             context, "handoff:" + t["key"])
        state["context"]["handoff_ticket_id"] = ticket
        state["active"] = None
        state["stack"] = []
        result = {"ticket_id": ticket}
        prefix = "已标记为紧急，" if context["priority"] == "urgent" else ""
        answer = f"{prefix}已转人工客服，工单 #{ticket}。您可以在这里继续发送消息，客服领取后会在本对话中回复。"
    elif route == "missing_token":
        answer = "请点击当前确认卡的“确认提交”，以便核对本次申请。"
    elif route == "cancel":
        answer = "当前没有在办申请。"
        if task:
            answer = f"已取消本次{task['title']}。"
            _finish(state)
            state.pop("replace", None)
            answer = _resume(state, answer)
    elif route == "multiple":
        answer = (
            "您提到了" + "和".join(t["result"]["detail"]) + "。请告诉我先办哪一项。"
        )
    elif route == "ambiguous":
        answer = "您希望我帮您查订单、查产品，还是办理退款或投诉？"
    elif route == "smalltalk":
        answer = _resume(state, "您好！我可以帮您查旅行产品、确认行程或办理售后。")
    elif route == "knowledge":
        answer = _resume(state, _knowledge(t))
    elif route == "product_overview":
        answer = _resume(state, q.product_overview())
    elif route == "order_deletion_help":
        answer = _resume(state, "目前无法删除订单记录，我没有删除任何订单。如果您想取消待支付订单或申请退款，请先告诉我您的具体需求和要处理的订单；也可以联系人工客服协助核实。")
    elif route == "order_cancellation_help":
        answer = _resume(state, "目前无法在客服对话中直接取消订单，我没有对订单进行任何操作。您可以联系人工客服核实；如需对已支付订单申请退款，请告诉我。")
    elif route == "human_hours":
        answer = _resume(state, "目前没有可核实的人工客服在线时间。您可以发送“转人工”，我会为您提交人工接续请求。")
    elif route == "order_list":
        answer = q.order_list_answer(t["owner"], t["result"]["detail"])
        if task and task["kind"] == "order" and task.get("waiting") == "order_id" and not task["slots"].get("order_id"):
            _finish(state)
        answer = _resume(state, answer)
    elif route == "extension":
        answer = _resume(
            state, q.EXTRA_QUERIES[t["result"]["detail"]][1](t["owner"], text)
        )
    elif route == "refund_status":
        number, oid = _order_input(text, obj)
        ref = q.order_ref(t["owner"], number, oid) if number or oid else None
        if (number or oid) and not ref:
            answer = "在您的账户下未找到该订单。"
        else:
            oid = (ref or {}).get("id") or state["context"].get("order_id")
            sql = "SELECT refund_request_no,status_code,requested_amount FROM refund_requests WHERE user_id=%s"
            rows = q.fetch_all(
                sql
                + (" AND order_id=%s" if oid else "")
                + " ORDER BY id DESC LIMIT 10",
                (t["owner"], oid) if oid else (t["owner"],),
            )
            labels = {
                "pending": "退款待审核",
                "approved": "已批准，待打款",
                "success": "模拟到账",
                "rejected": "已驳回",
            }
            answer = (
                "\n".join(
                    f"{r['refund_request_no']} · {r['requested_amount']} 元 · {labels.get(r['status_code'], r['status_code'])}"
                    for r in rows
                )
                or "未查到退款申请。"
            )
    elif route == "replace" and not re.search("使用新|换成新|切换", text):
        if re.search("保留|原订单", text):
            state.pop("replace")
            answer = _resume(state, "已保留原订单。")
        else:
            answer = "请回复“使用新订单”或“保留原订单”。"
    elif not task:
        answer = "请先告诉我您想办理的事项。"
    else:
        if route == "replace":
            ref = state.pop("replace")
            t = {**t, "obj": {"type": "order", "id": ref["id"]}}
            text = ""
        err = None
        if route == "edit":
            err = _edit(task, text)
            text = ""
        if not err:
            err = _bind_order(t, task, allow_replace=route == "replace")
        kind = task["kind"]
        slots = task["slots"]
        if err:
            answer = err
        elif kind in q.KINDS:
            q.extract_product(kind, slots, text, obj)
            prompt = q.product_missing(kind, slots)
            if prompt:
                answer = _next(task, "product", prompt)
            else:
                answer = q.product_answer(kind, slots)
                state["context"]["date"] = slots["date"]
                state["context"]["last_product"] = {"kind": kind, "slots": dict(slots)}
                _finish(state)
                answer = _resume(state, answer)
        elif kind == "itinerary":
            dates = q.dates_in(text)
            if dates:
                answer, rows = q.itinerary(t["owner"], dates[0])
                state["context"]["date"] = dates[0]
                ids = {r["order_id"] for r in rows}
                if len(ids) == 1:
                    state["context"].update(
                        order_id=rows[0]["order_id"], order_no=rows[0]["order_no"]
                    )
                _finish(state)
                answer = _resume(state, answer)
            else:
                answer = _next(task, "date", "您想查哪一天的行程？")
        elif not slots.get("order_id"):
            answer = _next(
                task, "order_id", "请发送本人订单卡片，或输入订单号（ORD 或 TR 开头）。"
            )
        elif kind == "order":
            answer = q.order_answer(t["owner"], slots["order_id"])
            state["context"]["last_lookup"] = answer[:3000]
            _finish(state)
            answer = _resume(state, answer)
        elif kind == "refund":
            answer, card = _refund(t, task, text)
        else:
            answer, card = _flow(t, task, text)
    return {"state": state, "answer": answer, "card": card, "result": result}


def execute(t):
    from time import perf_counter
    from pymysql import MySQLError

    start = perf_counter()
    try:
        output = run_business(t)
        status = "ok"
    except (TimeoutError, MySQLError) as exc:
        if t["route"] == "confirm":
            raise  # the owner transaction must roll back or be reconciled by the same request key
        status = type(exc).__name__
        output = {
            "answer": "业务查询暂时不可用，请稍后在本会话重试。",
            "state": t["state"],
            "card": None,
            "result": {},
        }
    except ValueError as exc:
        status = type(exc).__name__
        output = {
            "answer": "请核对输入的日期或金额，再试一次。",
            "state": t["state"],
            "card": None,
            "result": {},
        }
    return {
        **output,
        "trace": t["trace"]
        + [
            {
                "node": "business",
                "action": t["route"],
                "status": status,
                "waiting": (output["state"]["active"] or {}).get("waiting"),
                "ms": round((perf_counter() - start) * 1000, 2),
            }
        ],
    }


builder = StateGraph(Turn)
builder.add_node("recognize", classify)
builder.add_node("handle", execute)
builder.add_edge(START, "recognize")
builder.add_edge("recognize", "handle")
builder.add_edge("handle", END)
graph = builder.compile()
