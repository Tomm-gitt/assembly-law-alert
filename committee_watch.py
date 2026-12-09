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
INTEGRATED = "ALLBILLV2"
COMMITTEE_MEETINGS = "BILLJUDGECONF"
ALTERNATIVE_INFO = "https://likms.assembly.go.kr/bill/bi/bill/detail/anBillInfo.do"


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


def exact_rows(session, endpoint, linked, number, **filters):
    rows = status_monitor.safe_rows(session, endpoint, {
        "BILL_NO": number, "BILL_ID": linked, "pIndex": "1", "pSize": "100", **filters
    })
    matches = [row for row in rows
               if str(row.get("BILL_NO", "")) == number or str(row.get("BILL_ID", "")) == linked]
    if any(str(row.get("BILL_NO", "")) != number or str(row.get("BILL_ID", "")) != linked
           for row in matches):
        raise ValueError("REGISTER_IDENTITY_MISMATCH")
    return matches


def registry_record(session, linked, number):
    errors = []
    for endpoint, age in [(monitor.RECEIPT_API, False), (status_monitor.PROCESSED_API, True)]:
        try:
            rows = exact_rows(session, endpoint, linked, number, **({"AGE": monitor.AGE} if age else {}))
            if rows:
                return rows[0]
        except (RuntimeError, requests.RequestException) as exc:
            errors.append(exc)
    try:
        integrated = exact_rows(session, INTEGRATED, linked, number, ERACO=monitor.ERACO)
        meetings = exact_rows(session, COMMITTEE_MEETINGS, linked, number)
        if len(integrated) == 1 and meetings:
            return integrated[0]
    except (RuntimeError, requests.RequestException) as exc:
        errors.append(exc)
    if errors:
        raise RuntimeError("REGISTER_LOOKUP_FAILED") from errors[-1]
    return None


def official_members(session, target, linked):
    fields = {tag["name"]: tag.get("value", "") for tag in target.select("form#form input[name]")}
    if fields.get("billId") != linked:
        raise ValueError("ALTERNATIVE_IDENTITY_MISMATCH")
    response = session.post(ALTERNATIVE_INFO, data=fields, headers={
        **likms_successor._headers(), "X-Requested-With": "XMLHttpRequest",
        "Referer": DETAIL + "?" + urlencode({"billId": linked, "currMenuNo": "2600044"}),
    }, timeout=25)
    response.raise_for_status()
    doc = BeautifulSoup(response.content, "html.parser", from_encoding="utf-8")
    members = {}
    displayed_ids = set()
    for tag in doc.select("a[data-bill-id]"):
        explicit_number = tag.get("data-bill-no")
        no = (explicit_number or tag.get_text(strip=True)).strip()
        bill_id = tag["data-bill-id"].strip()
        if not bill_id or bill_id == linked:
            continue
        if not re.fullmatch(r"PRC_[A-Za-z0-9]+", bill_id):
            raise ValueError("OFFICIAL_MEMBER_IDENTITY_MISMATCH")
        displayed_ids.add(bill_id)
        if not explicit_number and not re.fullmatch(r"\d{7}", no):
            continue  # The desktop/mobile markup also links the bill title and icons.
        if not re.fullmatch(r"\d{7}", no):
            raise ValueError("OFFICIAL_MEMBER_IDENTITY_MISMATCH")
        if no in members and members[no] != bill_id:
            raise ValueError("OFFICIAL_MEMBER_IDENTITY_MISMATCH")
        members[no] = bill_id
    if not members or set(members.values()) != displayed_ids or len(displayed_ids) != len(members):
        raise ValueError("OFFICIAL_MEMBERS_UNAVAILABLE")
    return members


def observe(session, previous, no, bill_id, law, checked_at):
    # Each new observation retains last known evidence across outages. Current
    # state must independently be VERIFIED before a new group may be released.
    r = dict(previous or {}, origin=no, origin_id=bill_id, law=law, checked_at=checked_at)
    r.pop("error", None)
    try:
        try:
            original = page(session, bill_id)
        except requests.RequestException:
            if not r.get("linked_id"):
                raise
            # The official alternative's reverse list still has to prove the link.
            ids = {r["linked_id"]}
        else:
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
        members = official_members(session, target, linked)
        if members.get(no) != bill_id:
            raise ValueError("OFFICIAL_MEMBER_IDENTITY_MISMATCH")
        if r.get("official_members") and r["official_members"] != members:
            raise ValueError("OFFICIAL_MEMBERS_CHANGED")
        r["official_members"] = members
        record = registry_record(session, linked, label)
        if record:
            proposal_date = str(record.get("PPSL_DT") or record.get("PROPOSE_DT") or "")
            r.update(state="VERIFIED", verified_number=label,
                     review={"number": label, "id": linked, "title": name,
                             "published": proposal_date,
                             "proposer": record.get("PPSR_NM") or record.get("PPSR_KIND") or ""})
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
