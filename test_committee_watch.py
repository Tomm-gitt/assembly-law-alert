import unittest
from unittest.mock import Mock, patch
from bs4 import BeautifulSoup
import requests

import committee_watch as watch

ORIGINS = ["2205255", "2207513", "2212623", "2216393", "2216841", "2221449"]
LAW = "가맹사업거래의 공정화에 관한 법률"
TARGET = "PRC_TESTCOMMITTEE"
NUMBER = "2299999"  # test fixture only


def doc(title, body=""):
    return BeautifulSoup("<h3>" + title + "</h3>" + body, "html.parser")


class WatchTests(unittest.TestCase):
    def observations(self, prior, label, api=True, offline=False):
        def fetch(session, key):
            if offline:
                raise requests.Timeout()
            if key == TARGET:
                return doc(f"[{label}] {LAW} 일부개정법률안(대안)(정무위원장)")
            return doc(f"[{key[4:]}] {LAW} 일부개정법률안",
                       f'<input name="selRefBillId" value="{TARGET}"/>')
        members = {n: "PRC_"+n for n in ORIGINS}
        record = {"BILL_ID": TARGET, "BILL_NO": NUMBER, "PPSL_DT": "2026-12-05"} if api else None
        with (patch.object(watch, "page", side_effect=fetch),
              patch.object(watch, "registry_record", return_value=record),
              patch.object(watch, "official_members", return_value=members)):
            return {n: watch.observe(Mock(), prior.get(n), n, "PRC_"+n, LAW, "2026-12-05T00:00:00Z") for n in ORIGINS}

    def test_same_url_and_stage_draft_to_number(self):
        first = self.observations({}, "DD21230")
        self.assertTrue(all(x["state"] == "DRAFT" for x in first.values()))
        next_day = self.observations(first, NUMBER)
        for n in ORIGINS:
            self.assertEqual(first[n]["link"], next_day[n]["link"])
            self.assertTrue(watch.needs_watch(first[n], {"status_tracking": False}, {}))
            self.assertEqual(next_day[n]["verified_number"], NUMBER)
            self.assertEqual(next_day[n]["state"], "VERIFIED")

    def test_failed_publication_day_retries_next_day(self):
        first = self.observations({}, "DD21230")
        failed = self.observations(first, NUMBER, offline=True)
        self.assertTrue(all(x["state"] == "ERROR" for x in failed.values()))
        retry = self.observations(failed, NUMBER, api=False)
        self.assertTrue(all(x["candidate"] == NUMBER and x["state"] == "REGISTER_PENDING" for x in retry.values()))
        verified = self.observations(retry, NUMBER)
        self.assertTrue(all(x["state"] == "VERIFIED" for x in verified.values()))

    def test_registry_requires_both_exact_fallback_sources(self):
        matching = {"BILL_ID": TARGET, "BILL_NO": NUMBER, "PPSL_DT": "2026-12-05"}
        replies = {watch.INTEGRATED: [matching], watch.COMMITTEE_MEETINGS: [matching, matching]}
        def api(_session, endpoint, _params):
            if endpoint == watch.monitor.RECEIPT_API:
                raise requests.Timeout()
            return replies.get(endpoint, [])
        with patch.object(watch.status_monitor, "safe_rows", side_effect=api):
            self.assertEqual(watch.registry_record(Mock(), TARGET, NUMBER), matching)
            replies[watch.COMMITTEE_MEETINGS] = []
            with self.assertRaisesRegex(RuntimeError, "REGISTER_LOOKUP_FAILED"):
                watch.registry_record(Mock(), TARGET, NUMBER)
            replies[watch.COMMITTEE_MEETINGS] = [{**matching, "BILL_ID": "PRC_OTHER"}]
            with self.assertRaisesRegex(ValueError, "REGISTER_IDENTITY_MISMATCH"):
                watch.registry_record(Mock(), TARGET, NUMBER)

    def test_full_official_reverse_list_agrees_with_origin_identity(self):
        doc_with_origin = doc(f"[{ORIGINS[0]}] {LAW}", f'<input name="selRefBillId" value="{TARGET}"/>')
        target = doc(f"[{NUMBER}] {LAW} 일부개정법률안(대안)")
        with (patch.object(watch, "page", side_effect=[doc_with_origin, target]),
              patch.object(watch, "official_members", return_value={ORIGINS[1]: "PRC_OTHER"}),
              patch.object(watch, "registry_record") as registry):
            r = watch.observe(Mock(), {}, ORIGINS[0], "PRC_"+ORIGINS[0], LAW, "2026-12-05T00:00:00Z")
            self.assertEqual(r["state"], "ERROR")
            self.assertEqual(r["error"], "OFFICIAL_MEMBER_IDENTITY_MISMATCH")
            registry.assert_not_called()

    def test_official_desktop_and_mobile_link_markup(self):
        target = doc(f"[{NUMBER}] Alternative", f'<form id="form"><input name="billId" value="{TARGET}"></form>')
        session = Mock()
        session.post.return_value.content = (
            b'<a data-bill-id="PRC_ONE">2205255</a><a data-bill-id="PRC_ONE">Title</a>'
            b'<a data-bill-id="PRC_ONE"></a><a data-bill-id="PRC_ONE" data-bill-no="2205255">2205255</a>'
            b'<a data-bill-id="PRC_TWO">2216841</a>'
        )
        self.assertEqual(watch.official_members(session, target, TARGET), {"2205255": "PRC_ONE", "2216841": "PRC_TWO"})
        session.post.return_value.content += b'<a data-bill-id="PRC_INCOMPLETE">Title only</a>'
        with self.assertRaisesRegex(ValueError, "OFFICIAL_MEMBERS_UNAVAILABLE"):
            watch.official_members(session, target, TARGET)
