"""Read-only official-source audit. No HUB writes or messages."""
import json, os, concurrent.futures
from pathlib import Path
import requests
import monitor, status_monitor, post_plenary
import committee_watch
OUT=Path("lifecycle-audit");OUT.mkdir(exist_ok=True)
def audit(item):
 result=dict(item);session=requests.Session();session.headers.update(monitor.HEADERS)
 try:
  lookup={"bill_no":item["bill_no"],"bill_name":item["bill_name"]}
  rows={}
  for endpoint,age in [(monitor.MEMBER_BILLS_API,True),(status_monitor.PROCESSED_API,True),(monitor.RECEIPT_API,False)]:
   try:
    row=status_monitor.fetch_matching_row(session,endpoint,lookup,include_age=age)
    if row:rows[endpoint]=row
   except Exception as exc:result.setdefault("errors",[]).append(endpoint+":"+str(exc)[:200])
  result["official_rows"]=rows
  result["exact_found"]=bool(rows)
  if item["hub_stage"]=="공포" or item["bill_no"] in ["2215826","2213019"]:
   url=post_plenary.build_lawmaking_url(item)
   response=session.get(url,timeout=35);response.raise_for_status()
   (OUT/(item["bill_no"]+"-lawmaking.html")).write_bytes(response.content)
   ids=[str(r.get("BILL_ID") or "") for r in rows.values() if r.get("BILL_ID")]
   if ids:
    result["bill_id"]=ids[0]
    result["post"]=post_plenary.fetch_post_plenary_status({**item,"bill_id":ids[0]},session)
  return result
 except Exception as exc:
  result["error"]=str(exc)[:300];return result
 finally:session.close()
def committee_source_audit():
    """Read both Assembly tables by bill number, keeping committee dates distinct."""
    inventory = json.loads(Path("seen_bills.json").read_text())
    cache = Path("committee_successors.json")
    prior = json.loads(cache.read_text())["origins"] if cache.exists() else {}
    for no, saved in prior.items():
        inventory.setdefault(saved["origin_id"], {"bill_no": no, "matched_law": saved["law"]})
    checked_at = committee_watch.utc_now()
    def read_original(item):
        bill_id, record = item
        no = str(record.get("bill_no") or "")
        result = {"bill_no": no, "bill_id": bill_id, "sources": {}}
        with requests.Session() as session:
            session.headers.update(monitor.HEADERS)
            for endpoint, params in [(monitor.MEMBER_BILLS_API, {"AGE": monitor.AGE}),
                                     (status_monitor.JUDGE_API, {})]:
                try:
                    rows = status_monitor.safe_rows(session, endpoint, {
                        **params, "BILL_NO": no, "pIndex": "1", "pSize": "100"})
                    verified = [r for r in rows if str(r.get("BILL_NO") or "") == no
                                and (not r.get("BILL_ID") or r["BILL_ID"] == bill_id)]
                    if len(verified) != 1:
                        result["sources"][endpoint] = {"matches": len(verified)}
                        continue
                    r = verified[0]
                    result["sources"][endpoint] = {
                        "matches": 1, "committee": r.get("COMMITTEE") or r.get("JRCMIT_NM"),
                        "result": r.get("CMT_PROC_RESULT_CD") or r.get("JRCMIT_PROC_RSLT"),
                        "date": r.get("CMT_PROC_DT") or r.get("JRCMIT_PROC_DT"),
                        "link": r.get("DETAIL_LINK") or r.get("LINK_URL")}
                except (ValueError, RuntimeError, requests.RequestException) as exc:
                    result["sources"][endpoint] = {"error": type(exc).__name__}
            if committee_watch.needs_watch(prior.get(no), record, result["sources"]):
                watched = committee_watch.observe(session, prior.get(no), no, bill_id,
                                                   record.get("matched_law") or "", checked_at)
                # Preserve the committee decision so a newly relevant or recovered HUB
                # row can enroll without another stage-change event.
                official = {(src["committee"], src["date"]) for src in result["sources"].values()
                            if src.get("result") == "대안반영폐기" and src.get("committee") and src.get("date")}
                if len(official) == 1:
                    committee, day = official.pop()
                    if watched.get("decision_date", day) != day:
                        watched.update(state="CONFLICT", error="COMMITTEE_DATE_CHANGED")
                    else:
                        watched.update(committee=committee, decision_date=day, disposition="대안반영폐기")
                elif len(official) > 1:
                    watched.update(state="CONFLICT", error="COMMITTEE_SOURCES_DISAGREE")
                result["watch"] = watched
                if watched["state"] == "VERIFIED":
                    result["successor"] = {"bill_no": watched["verified_number"], "bill_id": watched["linked_id"],
                                           "relationship_source": "likms_selRefBillId"}
                elif watched["state"] == "ERROR":
                    result["successor"] = {"error": watched.get("error")}
                else:
                    result["successor"] = {"pending": True, "state": watched["state"]}
        return result
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        evidence = list(pool.map(read_original, inventory.items()))
    origins = {r["bill_no"]: r["watch"] for r in evidence if "watch" in r}
    if not set(prior).issubset(origins):
        raise RuntimeError("PRIOR_ORIGINAL_MISSING")
    snapshot = {"version": 1, "checked_at": checked_at, "origins": origins}
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    tmp.replace(cache)
    (OUT / "committee-decisions.json").write_text(json.dumps(evidence, ensure_ascii=False))
    for record in evidence:
        print("COMMITTEE_CHECK " + json.dumps(record, ensure_ascii=False), flush=True)

if __name__=="__main__":
 committee_source_audit()
 items=json.loads(Path("lifecycle_audit_input.json").read_text())
 with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(audit,items))
 (OUT/"results.json").write_text(json.dumps(results,ensure_ascii=False,indent=2))
 for r in results:print(json.dumps(r,ensure_ascii=False))
 print("READ_ONLY_AUDIT",len(results),"exact_found",sum(r.get("exact_found",False) for r in results))

