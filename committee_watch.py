"""Public Assembly observations only. No HUB decisions, recipients or Telegram transport."""
import re
from datetime import datetime, timezone
from urllib.parse import urlencode

from bs4 import BeautifulSoup
import requests
import likms_successor
import monitor
import status_monitor

DETAIL = likms_successor.LIKMS_DETAIL_URL


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def page(session, bill_id):
    response = session.get(DETAIL, params={"billId": bill_id, "currMenuNo": "2600044"},
                           headers=likms_successor._headers(), timeout=25)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return BeautifulSoup(response.text, "html.parser")


def heading(doc):
    for node in doc.select("h2, h3, h4, .bill_title, .subtit"):
        match = re.match(r"^\[([A-Z0-9]+)\]\s*(.+)$", " ".join(node.stripped_strings))
        if match:
            return match.group(1), match.group(2)
    raise ValueError("OFFICIAL_BILL_HEADING_MISSING")


def registered(session, linked, number):
    # Some APIs ignore BILL_ID. Require both returned identifiers, including when
    # querying the receipt register by the newly published number.
    failures = []
    for endpoint, age in [(monitor.RECEIPT_API, False), (status_monitor.PROCESSED_API, True)]:
        try:
            row = status_monitor.fetch_matching_row(session, endpoint, {"bill_no": number}, include_age=age)
        except (ValueError, RuntimeError, requests.RequestException) as exc:
            failures.append(type(exc).__name__)
            continue
        if row and str(row.get("BILL_ID")) == linked and str(row.get("BILL_NO")) == number:
            return True
    if failures:
        raise RuntimeError("REGISTER_LOOKUP_FAILED")
    return False


def observe(session, previous, no, bill_id, law, checked_at):
    # Each new observation retains last known evidence across outages. Current
    # state must independently be VERIFIED before a new group may be released.
    r = dict(previous or {}, origin=no, origin_id=bill_id, law=law, checked_at=checked_at)
    r.pop("error", None)
    try:
        original = page(session, bill_id)
        if heading(original)[0] != no:
            raise ValueError("ORIGINAL_IDENTITY_MISMATCH")
        ids = {tag.get("value", "").strip() for tag in original.select('input[name="selRefBillId"]')}
        ids.discard("")
        ids.discard(bill_id)
        if not ids:
            r["state"] = "RELATION_PENDING"
            return r
        if len(ids) != 1:
            raise ValueError("MULTIPLE_OFFICIAL_RELATIONS")
        linked = ids.pop()
        if not re.fullmatch(r"PRC_[A-Za-z0-9]+", linked):
            raise ValueError("INVALID_RELATION_ID")
        if previous and previous.get("linked_id") and previous["linked_id"] != linked:
            raise ValueError("OFFICIAL_RELATION_CHANGED")
        r.update(linked_id=linked, link=DETAIL + "?" + urlencode({"billId": linked}))
        target = page(session, linked)
        label, name = heading(target)
        if "(대안)" not in name or (law and monitor.match_watched_law(name) != law):
            raise ValueError("SUCCESSOR_HEADING_MISMATCH")
        r["label"] = label
        if re.fullmatch(r"DD\d+", label):
            if r.get("candidate"):
                raise ValueError("NUMBERED_TITLE_REVERTED")
            r["state"] = "DRAFT"
            return r
        if not re.fullmatch(r"\d{7}", label) or label == no:
            raise ValueError("UNKNOWN_OFFICIAL_LABEL")
        if r.get("candidate") and r["candidate"] != label:
            raise ValueError("OFFICIAL_NUMBER_CHANGED")
        r.update(candidate=label, first_numbered_at=r.get("first_numbered_at") or checked_at)
        if registered(session, linked, label):
            r.update(state="VERIFIED", verified_number=label)
        else:
            r["state"] = "REGISTER_PENDING"
    except Exception as exc:
        # Keep a newly seen number and official URL even if the API failed.
        r["state"] = "ERROR"
        r["error"] = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r"[A-Z_]+", str(exc)) else type(exc).__name__
    return r


def needs_watch(previous, record, sources):
    return bool(previous or record.get("alternative_successor_pending")
                or record.get("status") == "대안반영폐기" or record.get("alternative_reflection")
                or any(s.get("result") == "대안반영폐기" for s in sources.values()))
