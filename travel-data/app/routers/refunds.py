from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Path, Query, Request
from pydantic import BaseModel, Field

from ..database import db_cursor, fetch_all, fetch_one
from ..dependencies import get_current_user_id
from ..errors import forbidden, not_found
from ..support_refunds import legacy_application
from ..utils import count_total, format_datetime, money, parse_datetime, offset_limit

def support_enabled(request: Request, user_id: Annotated[int, Depends(get_current_user_id)]) -> bool:
    installed = fetch_one("""SELECT 1 FROM information_schema.tables
                             WHERE table_schema=DATABASE() AND table_name='cs_refunds'""")
    if installed:
        from ..support_auth import current

        actor = current(request)
        if actor["role"] != "traveler" or actor["user_id"] != user_id:
            raise forbidden("请使用本人旅客账号访问退款")
    return bool(installed)


router = APIRouter(prefix="/api/v1", tags=["refunds"], dependencies=[Depends(support_enabled)])

REFUND_REQUEST_STATUS_ENUM_DESC = "取值：pending=待处理，approved=审核通过，rejected=审核驳回，success=退款完成。"


class RefundRequestCreate(BaseModel):
    requestedAmount: Decimal = Field(description="本次申请退款金额，单位元；必须大于 0 且不能超过订单明细剩余可退金额。")
    reason: str = Field(description="退款原因，用于客服审核。")


def _ensure_order_owned(order_id: int, current_user_id: int) -> dict[str, Any]:
    order = fetch_one(
        """
        SELECT *
        FROM orders
        WHERE id = %s AND user_id = %s
        """,
        (order_id, current_user_id),
    )
    if order is None:
        raise not_found("订单不存在")
    return order


@router.post("/orders/{orderId}/items/{itemId}/refund-requests")
def create_refund_request(
    body: RefundRequestCreate,
    integrated: Annotated[bool, Depends(support_enabled)],
    order_id: Annotated[int, Path(alias="orderId", description="订单 ID，对应 orders.id；必须属于当前请求头用户。")],
    item_id: Annotated[int, Path(alias="itemId", description="订单明细 ID，对应 order_items.id；必须属于当前订单和当前用户。")],
    current_user_id: Annotated[int, Depends(get_current_user_id)],
    request_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    with db_cursor(read_committed=True) as (_, cursor):
        row = legacy_application(cursor, current_user_id, order_id, item_id, body.requestedAmount,
                                 body.reason, request_key or uuid4().hex, integrated)
    return {
        "refundRequestId": row["refund_request_id"],
        "refundRequestNo": row["refund_no"],
        "orderId": row["order_id"],
        "orderItemId": row["item_id"],
        "requestedAmount": row["amount"],
        "statusCode": row["status"],
        "requestedAt": format_datetime(datetime.fromisoformat(row["requested_at"])),
    }


@router.get("/refund-requests")
def list_refund_requests(
    current_user_id: Annotated[int, Depends(get_current_user_id)],
    status_code: Annotated[str | None, Query(alias="statusCode", description=f"退款申请状态筛选，{REFUND_REQUEST_STATUS_ENUM_DESC}")] = None,
    requested_from: Annotated[str | None, Query(alias="requestedFrom", description="退款申请时间下限，格式 YYYY-MM-DD HH:mm:ss 或 YYYY-MM-DDTHH:mm:ss，筛选 requested_at >= requestedFrom。")] = None,
    requested_to: Annotated[str | None, Query(alias="requestedTo", description="退款申请时间上限，格式 YYYY-MM-DD HH:mm:ss 或 YYYY-MM-DDTHH:mm:ss，筛选 requested_at <= requestedTo。")] = None,
    page_no: Annotated[int, Query(alias="pageNo", description="页码，从 1 开始。")] = 1,
    page_size: Annotated[int, Query(alias="pageSize", description="每页数量，默认 20，服务端最大限制 100。")] = 20,
):
    offset, limit = offset_limit(page_no, page_size)
    conditions = ["user_id = %s"]
    params: list[Any] = [current_user_id]
    if status_code:
        conditions.append("status_code = %s")
        params.append(status_code)
    if requested_from:
        conditions.append("requested_at >= %s")
        params.append(parse_datetime(requested_from, "requestedFrom"))
    if requested_to:
        conditions.append("requested_at <= %s")
        params.append(parse_datetime(requested_to, "requestedTo"))
    where_clause = " AND ".join(conditions)
    rows = fetch_all(
        f"""
        SELECT
            id, refund_request_no, order_id, order_item_id, requested_amount,
            approved_amount, status_code, requested_at, processed_at
        FROM refund_requests
        WHERE {where_clause}
        ORDER BY requested_at DESC, id DESC
        LIMIT %s OFFSET %s
        """,
        tuple(params + [limit, offset]),
    )
    total = count_total(
        f"""
        SELECT COUNT(*) AS total
        FROM refund_requests
        WHERE {where_clause}
        """,
        tuple(params),
    )
    return {
        "list": [
            {
                "refundRequestId": row["id"],
                "refundRequestNo": row["refund_request_no"],
                "orderId": row["order_id"],
                "orderItemId": row["order_item_id"],
                "requestedAmount": money(row["requested_amount"]),
                "approvedAmount": money(row["approved_amount"]),
                "statusCode": row["status_code"],
                "requestedAt": format_datetime(row["requested_at"]),
                "processedAt": format_datetime(row["processed_at"]),
            }
            for row in rows
        ],
        "pageNo": page_no,
        "pageSize": page_size,
        "total": total,
    }


@router.get("/refund-requests/{refundRequestId}")
def get_refund_request_detail(
    refund_request_id: Annotated[int, Path(alias="refundRequestId", description="退款申请 ID，对应 refund_requests.id；必须属于当前请求头用户。")],
    current_user_id: Annotated[int, Depends(get_current_user_id)],
):
    row = fetch_one(
        """
        SELECT
            rr.id, rr.refund_request_no, rr.order_id, rr.order_item_id, rr.requested_amount,
            rr.approved_amount, rr.status_code, rr.requested_at, rr.processed_at,
            r.id AS refund_id, r.refund_no, r.amount, r.status_code AS refund_status_code, r.processed_at AS refund_processed_at
        FROM refund_requests rr
        LEFT JOIN refund_records r ON r.refund_request_id = rr.id
        WHERE rr.id = %s AND rr.user_id = %s
        """,
        (refund_request_id, current_user_id),
    )
    if row is None:
        raise not_found("退款申请不存在")
    return {
        "refundRequestId": row["id"],
        "refundRequestNo": row["refund_request_no"],
        "orderId": row["order_id"],
        "orderItemId": row["order_item_id"],
        "requestedAmount": money(row["requested_amount"]),
        "approvedAmount": money(row["approved_amount"]),
        "statusCode": row["status_code"],
        "requestedAt": format_datetime(row["requested_at"]),
        "processedAt": format_datetime(row["processed_at"]),
        "refundRecord": {
            "refundId": row["refund_id"],
            "refundNo": row["refund_no"],
            "amount": money(row["amount"]),
            "statusCode": row["refund_status_code"],
            "processedAt": format_datetime(row["refund_processed_at"]),
        }
        if row["refund_id"] is not None
        else None,
    }


@router.get("/orders/{orderId}/refund-records")
def list_order_refund_records(
    order_id: Annotated[int, Path(alias="orderId", description="订单 ID，对应 orders.id；必须属于当前请求头用户。")],
    current_user_id: Annotated[int, Depends(get_current_user_id)],
):
    _ensure_order_owned(order_id, current_user_id)
    rows = fetch_all(
        """
        SELECT
            id, refund_no, refund_request_id, order_item_id, amount, status_code, processed_at, created_at
        FROM refund_records
        WHERE order_id = %s AND user_id = %s
        ORDER BY created_at DESC, id DESC
        """,
        (order_id, current_user_id),
    )
    return {
        "list": [
            {
                "refundId": row["id"],
                "refundNo": row["refund_no"],
                "refundRequestId": row["refund_request_id"],
                "orderItemId": row["order_item_id"],
                "amount": money(row["amount"]),
                "statusCode": row["status_code"],
                "processedAt": format_datetime(row["processed_at"]),
            }
            for row in rows
        ]
    }
