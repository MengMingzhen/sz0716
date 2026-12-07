"""Reduce common identifiers before sending text to models or storing gaps."""
import re


def redact_identifiers(text: str) -> str:
    text = re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", "[邮箱]", text, flags=re.I)
    text = re.sub(r"(?<!\d)\d{17}[\dXx](?![\dA-Za-z])", "[证件号]", text)
    text = re.sub(r"(?<!\d)1\d{10}(?!\d)", "[手机号]", text)
    return re.sub(r"(?<![A-Z0-9])(?:ORD|TR)(?=[A-Z0-9_-]*\d)[A-Z0-9_-]+", "[订单号]", text, flags=re.I)
