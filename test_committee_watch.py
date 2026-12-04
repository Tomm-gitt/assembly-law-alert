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
        with patch.object(watch, "page", side_effect=fetch), patch.object(watch, "registered", return_value=api):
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

    def test_register_requires_exact_number_and_internal_id(self):
        with patch.object(watch.status_monitor, "fetch_matching_row", return_value={"BILL_ID": "PRC_OTHER", "BILL_NO": NUMBER}):
            self.assertFalse(watch.registered(Mock(), TARGET, NUMBER))
        with patch.object(watch.status_monitor, "fetch_matching_row", side_effect=requests.Timeout):
            with self.assertRaisesRegex(RuntimeError, "REGISTER_LOOKUP_FAILED"):
                watch.registered(Mock(), TARGET, NUMBER)
