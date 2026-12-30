"""Validate/normalize raw extracted transactions into typed records (M6.3).

Money is stored as **integer minor units** (cents) - never float - so SUM is exact. Merchant names
are normalized to a fuzzy-match key. Pure and deterministic, so it is unit-tested without a model.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from doktok_contracts.media import ExtractedTransaction
from doktok_contracts.schemas import ExtractedRecord

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]")
_CENTS = Decimal("0.01")
_IRREGULAR = "irregular number grouping"
_NONSTD_FRAC = "non-standard fractional digits"


def _valid_grouped_int(int_part: str, sep: str) -> bool:
    groups = int_part.split(sep)
    if not groups or not groups[0].isdigit() or not (1 <= len(groups[0]) <= 3):
        return False
    return all(g.isdigit() and len(g) == 3 for g in groups[1:])


def _to_minor(normalized: str, negative: bool) -> int | None:
    try:
        value = Decimal(normalized).quantize(_CENTS, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    minor = int(value * 100)
    return -minor if negative else minor


def parse_amount_checked(raw: str | None) -> tuple[int | None, str | None]:
    """Parse an amount to ``(minor_units, suspect_reason)`` using exact Decimal arithmetic.

    Never strips separators blindly: irregular grouping returns ``(None, reason)`` and non-standard
    fractional digits (e.g. ``155,0250``) are treated as decimals with a suspect flag.
    """
    if not raw:
        return None, None
    text = re.sub(r"[^\d.,\-]", "", raw.strip())
    if not text or text in {"-", ".", ","}:
        return None, None
    negative = text.startswith("-")
    text = text.lstrip("-")
    if not text or "-" in text:
        return None, None

    if "," in text and "." in text:
        dec_sep = "," if text.rfind(",") > text.rfind(".") else "."
        th_sep = "." if dec_sep == "," else ","
        if text.count(dec_sep) != 1:
            return None, _IRREGULAR
        int_part, frac_part = text.split(dec_sep)
        if not frac_part.isdigit() or not _valid_grouped_int(int_part, th_sep):
            return None, _IRREGULAR
        int_digits = int_part.replace(th_sep, "")
        minor = _to_minor(f"{int_digits}.{frac_part}", negative)
        reason = _NONSTD_FRAC if len(frac_part) > 2 else None
        return minor, reason

    if "," in text:
        if text.count(",") > 1:
            if not _valid_grouped_int(text, ","):
                return None, _IRREGULAR
            return _to_minor(text.replace(",", ""), negative), None
        int_part, frac_part = text.split(",")
        if not int_part.isdigit() or not frac_part.isdigit():
            return None, _IRREGULAR
        if len(frac_part) <= 2:
            return _to_minor(f"{int_part}.{frac_part}", negative), None
        if len(frac_part) == 3 and 1 <= len(int_part) <= 3:
            return _to_minor(int_part + frac_part, negative), None
        # 4+ fractional digits (or ungrouped 3 decimals): decimal, never thousands.
        return _to_minor(f"{int_part}.{frac_part}", negative), _NONSTD_FRAC

    if "." in text:
        if text.count(".") > 1:
            if not _valid_grouped_int(text, "."):
                return None, _IRREGULAR
            return _to_minor(text.replace(".", ""), negative), None
        int_part, frac_part = text.split(".")
        if not (int_part.isdigit() or (not int_part and frac_part.isdigit())):
            return None, _IRREGULAR
        if frac_part and not frac_part.isdigit():
            return None, _IRREGULAR
        return _to_minor(f"{int_part or '0'}.{frac_part or '0'}", negative), None

    if not text.isdigit():
        return None, None
    return _to_minor(text, negative), None


def parse_amount_minor(raw: str | None) -> int | None:
    """Parse an amount string to integer minor units (cents). Handles ``,``/``.`` separators."""
    return parse_amount_checked(raw)[0]


def normalize_merchant(name: str | None) -> str | None:
    if not name:
        return None
    text = _WS.sub(" ", _PUNCT.sub(" ", name).casefold()).strip()
    return text or None


def _parse_date(raw: str | None) -> date | None:
    if not raw or not _ISO_DATE.match(raw.strip()):
        return None
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _currency(raw: str | None) -> str | None:
    if not raw:
        return None
    code = raw.strip().upper()
    return code if len(code) == 3 and code.isalpha() else None


def _direction(raw: str | None) -> str | None:
    if not raw:
        return None
    value = raw.strip().lower()
    return value if value in {"debit", "credit"} else None


def normalize_transaction(
    raw: ExtractedTransaction,
    *,
    tenant_id: str,
    document_id: str,
    record_type: str = "card_transaction",
) -> ExtractedRecord | None:
    """Build a typed record, or None if the row carries neither an amount nor a merchant."""
    amount_minor = parse_amount_minor(raw.amount)
    currency = _currency(raw.currency)
    if amount_minor is not None and currency is None:
        amount_minor = None  # the DB requires a currency for any stored amount
    merchant_raw = (raw.merchant or "").strip() or None
    description = (raw.description or "").strip() or None
    merchant_source = merchant_raw or description
    if amount_minor is None and not merchant_source:
        return None
    return ExtractedRecord(
        id=uuid.uuid4().hex,
        tenant_id=tenant_id,
        document_id=document_id,
        record_type=record_type,
        raw_text=(raw.raw_text or merchant_source or "").strip(),
        occurred_on=_parse_date(raw.date),
        amount_minor=amount_minor,
        currency=currency if amount_minor is not None else None,
        direction=_direction(raw.direction),
        merchant_raw=merchant_raw,
        merchant_normalized=normalize_merchant(merchant_source),
        description=description,
    )
