"""Read-only official-source audit. No HUB writes or messages."""
import json, os, concurrent.futures
from pathlib import Path
import requests
import monitor, status_monitor, post_plenary
from successor_resolution import find_verified_successor_bill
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
            for source in result["sources"].values():
                if source.get("result") == "대안반영폐기":
                    try:
                        relation = result["relation_evidence"] = {}
                        successor = find_verified_successor_bill(session, {**record, "bill_id": bill_id},
                                                                 {"committee_process_date": source.get("date")}, evidence=relation)
                        if successor:
                            result["successor"] = {"bill_no": successor["bill_no"],
                                                   "bill_id": successor["bill_id"],
                                                   "relationship_source": successor["relationship_source"]}
                        else:
                            result["successor"] = {"pending": True}
                            from bs4 import BeautifulSoup
                            for linked_id in relation.get("relation_bill_ids", []):
                                official = session.get("https://likms.assembly.go.kr/bill/bi/billDetailPage.do",
                                                       params={"billId": linked_id, "currMenuNo": "2600044"}, timeout=20)
                                official.raise_for_status()
                                official.encoding = official.apparent_encoding or "utf-8"
                                page = BeautifulSoup(official.text, "html.parser")
                                labels = []
                                for tag in page.select("h2, h3, h4, dt, th, .bill_title, .subtit"):
                                    label = tag.get_text(" ", strip=True)
                                    if label and (record.get("matched_law", "") in label or "의안번호" in label):
                                        sibling = tag.find_next_sibling()
                                        labels.append([label[:180], (sibling.get_text(" ", strip=True) if sibling else "")[:120]])
                                relation.setdefault("linked_headings", {})[linked_id] = labels[:8]
                    except (KeyError, ValueError, RuntimeError, requests.RequestException) as exc:
                        result["successor"] = {"error": type(exc).__name__}
                    break
        return result
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        evidence = list(pool.map(read_original, inventory.items()))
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

