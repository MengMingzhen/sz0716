"""Read-only, owner-scoped business queries used by the conversation graph."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date, timedelta

from .database import fetch_all, fetch_one
from .utils import local_now

STATUS = {
    "paid": "已支付",
    "pending_payment": "待支付",
    "cancelled": "已取消",
    "in_progress": "进行中",
    "finished": "已结束",
    "success": "支付成功",
    "pending": "等待支付",
    "failed": "支付失败",
    "closed": "已关闭",
}
TERMS = {
    "economy": "经济舱",
    "first_class": "一等座",
    "second_class": "二等座",
    "coach": "大巴",
    "wifi": "无线网络",
    "parking": "停车场",
    "gym": "健身房",
    "pool": "泳池",
    "breakfast": "早餐",
    "bar": "酒吧",
    "spa": "水疗",
    "comfort": "舒适型",
    "van": "商务车",
}
KINDS = {
    "hotel": "酒店",
    "scenic": "景区",
    "flight": "航班",
    "train": "火车",
    "bus": "汽车",
    "transfer": "接送",
}


def product_overview():
    """Describe product categories represented by active local business data."""
    rows = fetch_all("""
        SELECT 'hotel' AS kind, COUNT(*) AS n FROM hotels WHERE status_code='active'
        UNION ALL SELECT 'scenic',COUNT(*) FROM scenic_spots WHERE status_code='active'
        UNION ALL SELECT 'flight',COUNT(*) FROM flight_routes WHERE status_code='active'
        UNION ALL SELECT 'train',COUNT(*) FROM train_routes WHERE status_code='active'
        UNION ALL SELECT 'bus',COUNT(*) FROM bus_routes WHERE status_code='active'
        UNION ALL SELECT 'transfer',COUNT(*) FROM transfer_services WHERE status_code='active'
    """)
    names = {"hotel":"酒店住宿", "scenic":"景区门票", "flight":"机票", "train":"火车票",
             "bus":"汽车票", "transfer":"接送服务"}
    available = [names[row["kind"]] for row in rows if row["kind"] in names and row["n"] > 0]
    if not available:
        return "目前没有查到可展示的产品类型，您可以转人工进一步了解。"
    return ("目前可以咨询的产品类型有：" + "、".join(available) + "。"
            "具体价格和库存取决于日期及实际查询结果。您想了解哪类产品、哪个城市和日期？")
EXTRA_QUERIES: dict[str, tuple[tuple[str, ...], Callable[[int, str], str]]] = {}


def register_query(
    name: str, triggers: tuple[str, ...], handler: Callable[[int, str], str]
):
    """Register a read-only business adapter. Handlers receive the authenticated owner and question."""
    if not triggers or any(not word for word in triggers):
        raise ValueError("查询接口需要非空触发词")
    EXTRA_QUERIES[name] = (triggers, handler)


def dates_in(text: str, today: date | None = None) -> list[str]:
    today = today or local_now().date()
    result = []
    for match in re.finditer(
        r"(?:(\d{4})[-年/])?(\d{1,2})[-月/](\d{1,2})日?|今天|明天|后天|(?:下下|下|本|这)?(?:周|星期)[一二三四五六日天]",
        text,
    ):
        value = match.group()
        if match[2]:
            day = date(int(match[1] or today.year), int(match[2]), int(match[3]))
        elif value in ("今天", "明天", "后天"):
            day = today + timedelta(days=("今天", "明天", "后天").index(value))
        else:
            weekday = "一二三四五六日".index(value[-1].replace("天", "日"))
            weeks = 2 if value.startswith("下下") else int(value.startswith("下"))
            day = today + timedelta(days=weeks * 7 + weekday - today.weekday())
        result.append(day.isoformat())
    return result


def order_ref(owner: int, order_no=None, order_id=None):
    if order_no:
        return fetch_one(
            "SELECT id,order_no FROM orders WHERE user_id=%s AND order_no=%s",
            (owner, order_no),
        )
    if order_id:
        return fetch_one(
            "SELECT id,order_no FROM orders WHERE user_id=%s AND id=%s",
            (owner, order_id),
        )
    return None


def order_lines(owner: int, order_id: int):
    return fetch_all(
        """
        SELECT i.id,i.product_type_code,i.product_id,i.product_name,i.travel_time,i.travel_end_time,
               t.traveler_name, h.hotel_name, r.room_type_name
        FROM order_items i LEFT JOIN travelers t ON t.id=i.traveler_id AND t.user_id=i.user_id
        LEFT JOIN hotel_room_types r ON i.product_type_code='hotel_room' AND r.id=i.product_id
        LEFT JOIN hotels h ON h.id=r.hotel_id
        WHERE i.user_id=%s AND i.order_id=%s ORDER BY i.id
    """,
        (owner, order_id),
    )


def line_summary(item):
    label = {
        "hotel_room": "入住",
        "scenic_ticket": "游玩",
        "transfer_service": "接送",
    }.get(item["product_type_code"], "出发")
    parts = [item["product_name"]]
    if item.get("hotel_name"):
        parts = [item["hotel_name"], item["room_type_name"]]
    if item.get("travel_time"):
        parts.append(f"{label} {item['travel_time']}")
    if item.get("travel_end_time"):
        end = "退房" if label == "入住" else "结束"
        parts.append(f"{end} {item['travel_end_time']}")
    if item.get("traveler_name"):
        parts.append(f"出行人 {item['traveler_name']}")
    return " · ".join(parts)


def order_answer(owner: int, order_id: int):
    row = fetch_one(
        """
        SELECT o.*,p.status_code AS payment_status,p.paid_at AS payment_time
        FROM orders o LEFT JOIN payments p ON p.id=(
            SELECT id FROM payments WHERE order_id=o.id AND user_id=o.user_id
            ORDER BY (status_code='success') DESC,id DESC LIMIT 1)
        WHERE o.user_id=%s AND o.id=%s""",
        (owner, order_id),
    )
    if not row:
        return "在您的账户下未找到该订单，请核对订单号。"
    payment = STATUS.get(row["payment_status"], row["payment_status"] or "暂无支付记录")
    answer = (
        f"订单 {row['order_no']}，{STATUS.get(row['status_code'], row['status_code'])}。"
        f"应付 {row['payable_amount']} 元，实付 {row['paid_amount'] or 0} 元。{payment}。"
    )
    paid_at = row["payment_time"] or row["paid_at"]
    if paid_at:
        answer += f"支付时间 {paid_at}。"
    return "\n".join([answer, *(line_summary(i) for i in order_lines(owner, order_id))])


def order_list_answer(owner: int, category: str):
    """List the authenticated traveler's recent orders without choosing one."""
    filters = {
        "all": ("全部", None),
        "unfinished": ("未完成", ("pending_payment", "paid", "in_progress")),
        "unpaid": ("待支付", ("pending_payment",)),
        "finished": ("已完成", ("finished",)),
        "cancelled": ("已取消", ("cancelled",)),
    }
    label, statuses = filters[category]
    condition = ""
    params = [owner]
    if statuses:
        condition = " AND o.status_code IN (" + ",".join(["%s"] * len(statuses)) + ")"
        params.extend(statuses)
    rows = fetch_all("""
        SELECT o.id,o.order_no,o.status_code,o.payable_amount,o.created_at,
          (SELECT GROUP_CONCAT(DISTINCT i.product_name ORDER BY i.id SEPARATOR '、')
           FROM order_items i WHERE i.order_id=o.id AND i.user_id=o.user_id) AS products
        FROM orders o WHERE o.user_id=%s""" + condition +
        " ORDER BY o.created_at DESC,o.id DESC LIMIT 11", tuple(params))
    if not rows:
        return f"您的账户下暂时没有查到{label}订单。"
    lines = [f"为您查询到以下{label}订单（按下单时间排序）："]
    if category == "unfinished":
        lines.append("未完成包括待支付、已支付和进行中；已取消及已结束订单不包含在内。")
    for row in rows[:10]:
        lines.append(f"• {row['order_no']} · {STATUS.get(row['status_code'], row['status_code'])}"
                     f" · {row['products'] or '产品信息暂无'} · 应付 {row['payable_amount']} 元"
                     f" · 下单 {row['created_at']}")
    if len(rows) > 10:
        lines.append("这里只展示最近 10 笔，还有更多订单。")
    lines.append("想查看某笔订单详情或办理售后，请告诉我订单号或发送订单卡片。")
    return "\n".join(lines)


def itinerary(owner: int, when: str):
    rows = fetch_all(
        """
        SELECT o.id AS order_id,o.order_no,i.product_name,i.product_type_code,
               i.travel_time,i.travel_end_time,t.traveler_name,h.hotel_name,r.room_type_name
        FROM order_items i JOIN orders o ON o.id=i.order_id AND o.user_id=i.user_id
        LEFT JOIN travelers t ON t.id=i.traveler_id AND t.user_id=i.user_id
        LEFT JOIN hotel_room_types r ON i.product_type_code='hotel_room' AND r.id=i.product_id
        LEFT JOIN hotels h ON h.id=r.hotel_id
        WHERE i.user_id=%s AND o.status_code IN ('paid','in_progress','finished')
          AND i.status_code NOT IN ('refunded','cancelled','pending_payment')
          AND i.travel_time<DATE_ADD(%s,INTERVAL 1 DAY)
          AND COALESCE(i.travel_end_time,i.travel_time)>=%s ORDER BY i.travel_time,i.id
    """,
        (owner, when, when),
    )
    return "\n".join(
        [f"{when} 的行程", *(f"{r['order_no']} · {line_summary(r)}" for r in rows)]
    ) if rows else f"{when} 没有查到您的出行安排。", rows


def product_kind(text):
    terms = (
        ("transfer", "接送|接机|送机|包车|transfer"),
        ("train", r"火车|高铁|动车|列车|train|(?<![a-z0-9])[GDCZTKY]\d+"),
        (
            "flight",
            r"航班|飞机|机票|flight|(?<![a-z0-9])(?:[a-z]{2}|\d[a-z])[0-9]{3,4}",
        ),
        ("bus", "汽车|大巴|客运|bus"),
        ("scenic", "景区|景点|门票|景点|博物院|scenic"),
        ("hotel", "酒店|房型|宾馆|饭店|hotel"),
    )
    return next((k for k, expr in terms if re.search(expr, text, re.I)), None)


def _cities(text):
    rows = fetch_all(
        "SELECT id,area_name,area_full_name FROM areas WHERE `level`=2 AND status_code='active'"
    )
    hits = []
    for row in rows:
        name = row["area_name"]
        if name == "市辖区":
            name = row["area_full_name"].split("/")[0]
        name = name.removesuffix("市")
        if len(name) > 1 and name in text:
            hits.append((text.index(name), row["id"], name))
    return sorted(hits)


def extract_product(kind, slots, text, obj):
    if obj.get("type") == "product":
        slots.update({k: obj[k] for k in ("date", "check_out") if obj.get(k)})
        slots["product_id"] = obj["id"]
    dates = dates_in(text)
    if dates:
        if (
            kind == "hotel"
            and slots.get("date")
            and len(dates) == 1
            and not slots.get("check_out")
        ):
            slots["check_out"] = dates[0]
        else:
            slots["date"] = dates[0]
            if len(dates) > 1:
                slots["check_out"] = dates[1]
    if kind == "hotel" and slots.get("date") and re.search("一晚|1晚", text):
        slots["check_out"] = (
            date.fromisoformat(slots["date"]) + timedelta(days=1)
        ).isoformat()
    cities = _cities(text)
    if cities:
        if kind in ("hotel", "scenic"):
            if slots.get("city") != cities[0][1]:
                slots.pop("district", None)
            slots["city"] = slots["origin"] = cities[0][1]
            slots.pop("destination", None)
        elif (
            slots.get("origin")
            and not slots.get("destination")
            and len(cities) == 1
            and slots["origin"] != cities[0][1]
        ):
            slots["destination"] = cities[0][1]
        else:
            slots["city"] = slots["origin"] = cities[0][1]
            if len(cities) > 1:
                slots["destination"] = cities[-1][1]
    if kind in ("flight", "train"):
        pattern = (
            r"(?<![a-z0-9])([A-Z]{2}|\d[A-Z])(\d{3,4})(?!\d)"
            if kind == "flight"
            else r"(?<![a-z0-9])[GDCTZKY]\d+(?!\d)"
        )
        match = re.search(pattern, text, re.I)
        if match:
            slots["number"] = match[0].upper()
    if kind in ("hotel", "scenic", "transfer") and text:
        table, col = {
            "hotel": ("hotels", "hotel_name"),
            "scenic": ("scenic_spots", "scenic_name"),
            "transfer": ("transfer_services", "service_name"),
        }[kind]
        match = fetch_one(
            f"SELECT id FROM {table} WHERE status_code='active' AND LOCATE({col},%s)>0 ORDER BY CHAR_LENGTH({col}) DESC LIMIT 1",
            (text,),
        )
        if match:
            slots["product_id"] = match["id"]
    if kind == "hotel":
        if slots.get("city"):
            districts = fetch_all(
                "SELECT area_name,parent_id FROM areas WHERE `level`=3 AND status_code='active' AND parent_id=%s",
                (slots["city"],),
            )
            district = max((r["area_name"] for r in districts if r["area_name"] in text),
                           key=len, default=None)
            if district:
                slots["district"] = district
        budget = re.search(
            r"(?<!\d)(\d{1,5})\s*(?:～|~|－|-|—|到|至)\s*(\d{1,5})(?=\s*(?:元|块|/晚|一晚|每晚))",
            text,
        )
        if budget and int(budget[1]) <= int(budget[2]):
            slots["min_price"], slots["max_price"] = int(budget[1]), int(budget[2])
        for words, code in (("五5", "5"), ("四4", "4"), ("三3", "3")):
            if re.search(f"[{words}]星", text):
                slots["stars"] = code
        if "度假" in text:
            slots["hotel_type"] = "resort"


def product_missing(kind, slots):
    if not slots.get("product_id"):
        if kind in ("flight", "train", "bus") and not slots.get("number"):
            if not slots.get("origin"):
                return "请提供出发城市或班次编号。"
            if not slots.get("destination"):
                return "请提供到达城市。"
        elif kind in ("hotel", "scenic", "transfer") and not slots.get("city"):
            return "请提供城市或具体产品名称。"
    if not slots.get("date"):
        return "请告诉我入住日期。" if kind == "hotel" else "请告诉我出行日期。"
    if kind == "hotel":
        if not slots.get("check_out"):
            return "请告诉我退房日期。"
        if slots["check_out"] <= slots["date"]:
            slots.pop("check_out")
            return "退房日期应晚于入住日期，请重新提供退房日期。"
    return None


def product_answer(kind: str, s: dict) -> str:
    conditions, params = [], []

    def equal(column, key):
        if s.get(key) is not None:
            conditions.append(f"{column}=%s")
            params.append(s[key])

    if kind in ("hotel", "scenic", "transfer"):
        equal("p.id", "product_id")
        equal("p.area_id", "city")
    if kind == "hotel":
        equal("p.star_rating_code", "stars")
        equal("p.hotel_type_code", "hotel_type")
        if s.get("district"):
            conditions.append("p.address LIKE %s")
            params.append("%" + s["district"] + "%")
        if s.get("min_price") is not None:
            conditions.append("d.sale_price_amount>=%s")
            params.append(s["min_price"])
        if s.get("max_price") is not None:
            conditions.append("d.sale_price_amount<=%s")
            params.append(s["max_price"])
        sql = """SELECT p.id,p.hotel_name,p.address,p.facility_payload,p.check_in_time,p.check_out_time,
                    r.room_type_name, MIN(d.sale_price_amount) AS low,MAX(d.sale_price_amount) AS high
                 FROM hotels p JOIN hotel_room_types r ON r.hotel_id=p.id AND r.status_code='active'
                 JOIN hotel_room_daily d ON d.room_type_id=r.id AND d.available_inventory>0 AND d.status_code='active'
                 WHERE p.status_code='active' AND d.business_date>=%s AND d.business_date<%s"""
        first = [s["date"], s["check_out"]]
        tail = " GROUP BY p.id,r.id HAVING COUNT(DISTINCT d.business_date)=DATEDIFF(%s,%s) ORDER BY low,p.id,r.id"
        last = [s["check_out"], s["date"]]
    elif kind == "scenic":
        sql = """SELECT p.id,p.scenic_name,p.rating_code,p.open_time,p.close_time,p.summary,t.ticket_type_name,d.sale_price_amount
                 FROM scenic_spots p JOIN scenic_ticket_types t ON t.scenic_spot_id=p.id AND t.status_code='active'
                 JOIN scenic_ticket_daily d ON d.ticket_type_id=t.id AND d.available_inventory>0 AND d.status_code='active'
                 WHERE p.status_code='active' AND d.business_date=%s"""
        first, tail, last = [s["date"]], " ORDER BY p.id,t.id", []
    elif kind == "transfer":
        sql = """SELECT p.id,p.service_name,p.vehicle_type_code,p.passenger_capacity,
                        a.area_name AS pickup,b.area_name AS dropoff,r.price_amount
                 FROM transfer_services p JOIN transfer_service_area_rules r ON r.transfer_service_id=p.id AND r.status_code='active'
                 JOIN areas a ON a.id=r.pickup_area_id JOIN areas b ON b.id=r.dropoff_area_id
                 JOIN transfer_capacity_calendar d ON d.transfer_service_id=p.id AND d.available_inventory>0 AND d.status_code='active'
                 WHERE p.status_code='active' AND d.business_date=%s"""
        first, tail, last = [s["date"]], " ORDER BY p.id,r.id", []
    else:
        number, inventory, cls = {
            "flight": ("flight_no", "cabin", "cabin"),
            "train": ("train_no", "seat", "seat"),
            "bus": ("route_name", "seat", "seat"),
        }[kind]
        equal("p.id", "product_id")
        equal("p." + number, "number")
        equal("p.departure_area_id", "origin")
        equal("p.arrival_area_id", "destination")
        sql = f"""SELECT p.{number} AS number,d.departure_time,d.arrival_time,
                         a.hub_name AS origin,b.hub_name AS dest,i.{cls}_class_code AS class_code,i.sale_price_amount
                  FROM {kind}_routes p JOIN {kind}_departures d ON d.{kind}_route_id=p.id AND d.status_code='scheduled'
                  JOIN {kind}_{inventory}_inventory i ON i.{kind}_departure_id=d.id AND i.status_code='active' AND i.available_inventory>0
                  JOIN transport_hubs a ON a.id=p.departure_hub_id JOIN transport_hubs b ON b.id=p.arrival_hub_id
                  WHERE p.status_code='active' AND d.departure_time>=%s AND d.departure_time<DATE_ADD(%s,INTERVAL 1 DAY)"""
        first, tail, last = (
            [s["date"], s["date"]],
            " ORDER BY d.departure_time,p.id,i.id",
            [],
        )
    filters = "".join(" AND " + cond for cond in conditions)
    rows = fetch_all(sql + filters + tail + " LIMIT 13", tuple(first + params + last))
    if not rows:
        if kind == "hotel" and (s.get("district") or s.get("min_price") is not None or s.get("max_price") is not None):
            limits = [s["district"]] if s.get("district") else []
            if s.get("min_price") is not None and s.get("max_price") is not None:
                limits.append(f"每晚 {s['min_price']}～{s['max_price']} 元")
            elif s.get("min_price") is not None:
                limits.append(f"每晚不低于 {s['min_price']} 元")
            elif s.get("max_price") is not None:
                limits.append(f"每晚不高于 {s['max_price']} 元")
            return f"{s['date']} 没有查到符合{'、'.join(limits)}条件的可售酒店记录。"
        return f"{s['date']} 没有查到符合条件的可售{KINDS[kind]}记录。"
    answer = [
        f"{s['date']} 的{KINDS[kind]}查询结果"
        + ("（前 12 条）" if len(rows) > 12 else "")
    ]
    for r in rows[:12]:
        if kind == "hotel":
            tags = r["facility_payload"] or []
            if isinstance(tags, str):
                tags = json.loads(tags)
            facilities = "、".join(TERMS.get(t, t) for t in tags) or "未提供"
            answer.append(
                f"{r['hotel_name']} · {r['room_type_name']}，每晚 {r['low']}–{r['high']} 元。{r['address']}；设施 {facilities}；入住 {r['check_in_time']}，退房 {r['check_out_time']}。"
            )
        elif kind == "scenic":
            answer.append(
                f"{r['scenic_name']}（{r['rating_code']}）· {r['ticket_type_name']} {r['sale_price_amount']} 元，开放 {r['open_time']}–{r['close_time']}。{r['summary'] or ''}"
            )
        elif kind == "transfer":
            vehicle = {"economy": "经济型", "business": "商务型", **TERMS}.get(
                r["vehicle_type_code"], r["vehicle_type_code"]
            )
            answer.append(
                f"{r['service_name']} · {vehicle}，可载 {r['passenger_capacity']} 人。{r['pickup']} → {r['dropoff']}，报价 {r['price_amount']} 元。"
            )
        else:
            cls = {"business": "商务舱" if kind == "flight" else "商务座", **TERMS}.get(
                r["class_code"], r["class_code"]
            )
            answer.append(
                f"{r['number']} · {r['origin']} {r['departure_time']} 出发，{r['dest']} {r['arrival_time']} 到达；{cls} {r['sale_price_amount']} 元。"
            )
    return "\n".join(answer)


def policy_for_item(item, question):
    """Use the booking rule belonging to this item's parent when the requested fact exists."""
    if not re.search("退|取消", question):
        return None
    kind = item["product_type_code"]
    if kind == "hotel_room":
        row = fetch_one(
            """SELECT b.rule_payload,h.hotel_name AS name FROM hotel_room_types r
                        JOIN hotels h ON h.id=r.hotel_id JOIN hotel_booking_rules b ON b.hotel_id=h.id
                        WHERE r.id=%s AND b.status_code='active'""",
            (item["product_id"],),
        )
    elif kind == "scenic_ticket":
        row = fetch_one(
            """SELECT b.rule_payload,p.scenic_name AS name FROM scenic_ticket_types t
                        JOIN scenic_spots p ON p.id=t.scenic_spot_id JOIN scenic_booking_rules b ON b.scenic_spot_id=p.id
                        WHERE t.id=%s AND b.status_code='active'""",
            (item["product_id"],),
        )
    else:
        return None
    if not row:
        return None
    rules = row["rule_payload"] or {}
    if isinstance(rules, str):
        rules = json.loads(rules)
    if kind == "hotel_room" and "cancel_before_hours" in rules:
        fact = f"预订规则列明取消提前量为 {rules['cancel_before_hours']} 小时。"
    elif kind == "scenic_ticket" and "refund_rule" in rules:
        support = rules.get("support_refund")
        eligibility = "规则标记支持申请退款；" if support is True else "规则标记不支持退款；" if support is False else ""
        fact = f"{eligibility}退款条款为 {rules['refund_rule']}。具体条件及费用仍需人工核实。"
    else:
        return None
    return f"{item['product_name']}：{fact}\n依据：{row['name']} · 预订规则"
