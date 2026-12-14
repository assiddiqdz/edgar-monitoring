"""Tests de monitor_form4.py (aucun accès réseau).

Lancer depuis la racine du repo :
    python -m unittest discover -s tests -v
"""
import csv
import html
import json
import os
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SEC_USER_AGENT", "Tests tests@example.com")

import monitor_form4 as m  # noqa: E402

ENV_KEYS = [
    "ENABLED_SECTORS", "MIN_BUY_USD", "MIN_SELL_USD", "MIN_BUY_USD_BY_SECTOR",
    "MIN_SELL_USD_BY_SECTOR", "IGNORE_10B5_1_SELLS", "CLUSTER_DAYS",
    "CLUSTER_MIN_INSIDERS", "CLUSTER_MIN_USD", "WATCH_8K_ITEMS", "ENABLED_FEEDS",
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GROQ_API_KEY", "GEMINI_API_KEY",
    "DRY_RUN", "REPLAY_KEYS", "ENABLED_FEEDS", "FINNHUB_API_KEY", "NASDAQ_ONLY",
]


def day(offset: int = 0) -> str:
    """Date AAAA-MM-JJ à `offset` jours d'aujourd'hui."""
    return (datetime.now(timezone.utc) + timedelta(days=offset)).strftime("%Y-%m-%d")


def form4_xml(lines, owners=None, plan="0", cik="0000111111"):
    """lines : (code, shares, price, date, owned_after[, 'D'/'I'])."""
    owners = owners or [("Alice A", {"officer": "CEO"})]
    owner_xml = ""
    for name, rel in owners:
        owner_xml += (
            "<reportingOwner><reportingOwnerId><rptOwnerName>%s</rptOwnerName>"
            "</reportingOwnerId><reportingOwnerRelationship>"
            "<isDirector>%d</isDirector><isOfficer>%d</isOfficer>"
            "<isTenPercentOwner>%d</isTenPercentOwner><officerTitle>%s</officerTitle>"
            "</reportingOwnerRelationship></reportingOwner>"
            % (
                name,
                1 if rel.get("director") else 0,
                1 if rel.get("officer") else 0,
                1 if rel.get("ten") else 0,
                rel.get("officer", ""),
            )
        )
    tx_xml = ""
    for line in lines:
        code, shares, price, date, after = line[:5]
        holding = line[5] if len(line) > 5 else "D"
        tx_xml += (
            "<nonDerivativeTransaction><transactionDate><value>%s</value></transactionDate>"
            "<transactionCoding><transactionCode>%s</transactionCode></transactionCoding>"
            "<transactionAmounts><transactionShares><value>%s</value></transactionShares>"
            "<transactionPricePerShare><value>%s</value></transactionPricePerShare>"
            "</transactionAmounts><postTransactionAmounts><sharesOwnedFollowingTransaction>"
            "<value>%s</value></sharesOwnedFollowingTransaction></postTransactionAmounts>"
            "<ownershipNature><directOrIndirectOwnership><value>%s</value>"
            "</directOrIndirectOwnership></ownershipNature></nonDerivativeTransaction>"
            % (date, code, shares, price, after, holding)
        )
    return (
        "<ownershipDocument><aff10b5One>%s</aff10b5One><issuer><issuerCik>%s</issuerCik>"
        "<issuerName>TestCo</issuerName><issuerTradingSymbol>TST</issuerTradingSymbol></issuer>"
        "%s<nonDerivativeTable>%s</nonDerivativeTable></ownershipDocument>"
        % (plan, cik, owner_xml, tx_xml)
    )


def make_buy(owner="Alice A", total=50000.0, date=None, role="Officer (CEO)", after=900000.0):
    shares = 1000.0
    return {
        "company": "TestCo", "ticker": "TST", "owner": owner, "role": role,
        "shares": shares, "price": total / shares, "total_usd": total,
        "date": date or day(0), "owned_after": after, "plan_10b5_1": False, "lines": 1,
    }


class BaseTest(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        os.environ["MIN_BUY_USD"] = "10000"
        os.environ["TELEGRAM_BOT_TOKEN"] = "t"
        os.environ["TELEGRAM_CHAT_ID"] = "c"
        self.sent = []
        patches = [
            mock.patch.object(m, "send_telegram_alert",
                              side_effect=lambda t, c, msg: self.sent.append(msg)),
            mock.patch.object(m, "analyze_buy", return_value=None),
            mock.patch.object(m, "fetch_daily_bars", return_value=[]),
            mock.patch.object(m, "fetch_daily_ohlcv", return_value=[]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        for k, v in self._env.items():
            if v is not None:
                os.environ[k] = v


class ParseForm4Tests(unittest.TestCase):
    def test_lines_are_aggregated_before_threshold(self):
        xml = form4_xml([("P", 1000, 4, "2026-12-01", 5000)] * 3 +
                        [("P", 1000, 4, "2026-12-01", 8000)])
        _, buys, _ = m.parse_form4_xml(xml, 10000, 500000)
        self.assertEqual(len(buys), 1)
        b = buys[0]
        self.assertEqual(b["shares"], 4000)
        self.assertAlmostEqual(b["total_usd"], 16000)
        self.assertAlmostEqual(b["price"], 4.0)
        self.assertEqual(b["lines"], 4)
        self.assertEqual(b["owned_after"], 8000)  # position après la dernière ligne

    def test_each_line_below_threshold_but_total_above(self):
        xml = form4_xml([("P", 700, 5, "2026-12-01", 1)] * 4)  # 4 x 3 500 = 14 000
        _, buys, _ = m.parse_form4_xml(xml, 10000, 500000)
        self.assertEqual(len(buys), 1)
        self.assertAlmostEqual(buys[0]["total_usd"], 14000)

    def test_different_dates_are_not_merged(self):
        xml = form4_xml([("P", 3000, 5, "2026-12-01", 1), ("P", 3000, 5, "2026-12-02", 1)])
        _, buys, _ = m.parse_form4_xml(xml, 10000, 500000)
        self.assertEqual(len(buys), 2)

    def test_direct_and_indirect_holdings_are_separate(self):
        xml = form4_xml([("P", 3000, 5, "2026-12-01", 100, "D"),
                         ("P", 3000, 5, "2026-12-01", 900, "I")])
        _, buys, _ = m.parse_form4_xml(xml, 10000, 500000)
        self.assertEqual(len(buys), 2)

    def test_ignores_non_open_market_codes(self):
        xml = form4_xml([("A", 5000, 10, "2026-12-01", 1), ("M", 5000, 10, "2026-12-01", 1),
                         ("F", 5000, 10, "2026-12-01", 1), ("G", 5000, 10, "2026-12-01", 1)])
        _, buys, sells = m.parse_form4_xml(xml, 1, 1)
        self.assertEqual((buys, sells), ([], []))

    def test_sales_use_their_own_threshold(self):
        xml = form4_xml([("S", 60000, 10, "2026-12-01", 1)])
        _, _, sells = m.parse_form4_xml(xml, 10000, 500000)
        self.assertEqual(len(sells), 1)
        _, _, sells = m.parse_form4_xml(xml, 10000, 700000)
        self.assertEqual(sells, [])

    def test_multiple_reporting_owners(self):
        xml = form4_xml(
            [("P", 5000, 10, "2026-12-01", 1)],
            owners=[("Alice A", {"officer": "CEO", "director": True}),
                    ("Fund LP", {"ten": True})],
        )
        _, buys, _ = m.parse_form4_xml(xml, 10000, 500000)
        b = buys[0]
        self.assertEqual(b["owner"], "Alice A / Fund LP")
        self.assertEqual(b["role"], "Déclaration conjointe (attribution ambiguë)")
        self.assertNotIn("CEO", b["role"])
        self.assertIn("Officer (CEO)", b["joint_roles"])

    def test_plan_10b5_1_flag(self):
        xml = form4_xml([("S", 60000, 10, "2026-12-01", 1)], plan="1")
        _, _, sells = m.parse_form4_xml(xml, 10000, 1)
        self.assertTrue(sells[0]["plan_10b5_1"])

    def test_invalid_numbers_are_skipped(self):
        xml = form4_xml([("P", "abc", 10, "2026-12-01", 1), ("P", 5000, 10, "2026-12-01", 1)])
        _, buys, _ = m.parse_form4_xml(xml, 10000, 500000)
        self.assertEqual(len(buys), 1)


class SectorTests(BaseTest):
    def test_default_sectors_and_thresholds(self):
        ctx = m.Ctx()
        self.assertEqual(ctx.enabled_sectors, ["tech", "biopharma"])
        self.assertEqual(ctx.buy_threshold("tech"), 10000)
        self.assertEqual(ctx.min_buy_any, 10000)

    def test_bank_threshold_and_overrides(self):
        os.environ["ENABLED_SECTORS"] = "tech,banks,energy,foo"
        os.environ["MIN_BUY_USD_BY_SECTOR"] = "energy=15000,tech=abc"
        ctx = m.Ctx()
        self.assertEqual(ctx.enabled_sectors, ["tech", "banks", "energy"])
        self.assertEqual(ctx.buy_threshold("banks"), 25000)
        self.assertEqual(ctx.buy_threshold("energy"), 15000)
        self.assertEqual(ctx.buy_threshold("tech"), 10000)

    def test_sector_key_matches_ranges_and_codes(self):
        enabled = ["tech", "biopharma", "banks", "energy"]
        self.assertEqual(m.sector_key("7372", enabled), "tech")
        self.assertEqual(m.sector_key("2834", enabled), "biopharma")
        self.assertEqual(m.sector_key("6022", enabled), "banks")
        self.assertEqual(m.sector_key("1311", enabled), "energy")
        self.assertIsNone(m.sector_key("5812", enabled))
        self.assertIsNone(m.sector_key("6022", ["tech"]))
        self.assertIsNone(m.sector_key("", enabled))


class ClusterTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.ctx = m.Ctx()

    def buy(self, **kw):
        alertable = kw.pop("alertable", True)
        m.process_buy(self.ctx, make_buy(**kw), "0000111111", "Tech", "7372", "Software",
                      "http://x/f.xml", "2026-12-04T10:00:00-05:00", alertable)

    def titles(self):
        return [s.split("\n")[0] for s in self.sent]

    def test_second_insider_triggers_cluster(self):
        self.buy(owner="Alice A")
        self.buy(owner="Bob B", date=day(-2))
        self.assertEqual(len(self.sent), 3)  # 2 achats + 1 groupé
        self.assertTrue(any("Achats groupés" in t for t in self.titles()))

    def test_cluster_uses_transaction_date_not_detection_date(self):
        self.buy(owner="Alice A", date=day(-30))
        self.buy(owner="Bob B", date=day(0))  # détectés ensemble, 30 jours d'écart
        self.assertFalse(any("Achats groupés" in t for t in self.titles()))

    def test_same_insider_is_not_a_cluster(self):
        self.buy(owner="Alice A", date=day(-1), total=50000)
        self.buy(owner="Alice A", date=day(0), total=60000)
        self.assertFalse(any("Achats groupés" in t for t in self.titles()))

    def test_small_buy_counts_toward_cluster_without_own_alert(self):
        self.buy(owner="Alice A", total=50000)
        self.buy(owner="Bob B", total=6000, alertable=False)
        self.assertEqual(len(self.sent), 2)  # achat de Alice + groupé (pas d'alerte pour Bob seul)
        self.assertEqual(sum("Insider Buy" in t for t in self.titles()), 1)
        self.assertTrue(any("Achats groupés" in t for t in self.titles()))

    def test_only_small_buys_send_nothing(self):
        self.buy(owner="Alice A", total=6000, alertable=False)
        self.buy(owner="Bob B", total=7000, alertable=False)
        self.assertEqual(self.sent, [])

    def test_replaying_the_same_buy_sends_nothing_twice(self):
        self.buy(owner="Alice A")
        self.buy(owner="Alice A")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.ctx.history), 1)

    def test_failed_send_is_completed_on_retry_without_duplicates(self):
        self.buy(owner="Alice A")
        calls = {"n": 0}

        def flaky(token, chat, msg):
            calls["n"] += 1
            if calls["n"] == 2:  # 1er envoi OK (achat de Bob), 2e envoi (groupé) échoue
                raise RuntimeError("Telegram indisponible")
            self.sent.append(msg)

        with mock.patch.object(m, "send_telegram_alert", side_effect=flaky):
            with self.assertRaises(RuntimeError):
                self.buy(owner="Bob B", date=day(-1))
            self.buy(owner="Bob B", date=day(-1))  # reprise
        titles = self.titles()
        self.assertEqual(sum("Insider Buy" in t for t in titles), 2)  # Alice + Bob, pas de doublon
        self.assertEqual(sum("Achats groupés" in t for t in titles), 1)

    def test_journal_rows_are_recorded(self):
        self.buy(owner="Alice A")
        rows = self.ctx.journal_rows
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["alert_type"], "buy")
        self.assertEqual(rows[0]["score_version"], m.SCORE_VERSION)
        self.assertIn(rows[0]["signal"], {"Faible", "Moyen", "Fort"})


class Form4HandlerTests(BaseTest):
    def run_handler(self, xml, sic="7372", env=None):
        os.environ.update(env or {})
        ctx = m.Ctx()
        with mock.patch.object(m, "find_xml_url", return_value="http://x/f.xml"), \
             mock.patch.object(m, "sec_get", return_value=mock.Mock(text=xml)), \
             mock.patch.object(m, "get_company_sic", return_value=(sic, "desc")):
            m.handle_form4(ctx, {"filing_url": "http://idx", "updated": "2026-12-04T10:00:00Z"})
        return ctx

    def test_split_buys_trigger_one_alert(self):
        xml = form4_xml([("P", 700, 5, day(0), 1)] * 4)
        self.run_handler(xml)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("4 lignes regroupées", self.sent[0])

    def test_bank_uses_higher_threshold(self):
        xml = form4_xml([("P", 3000, 5, day(0), 1)])  # 15 000 $
        self.run_handler(xml, sic="6022", env={"ENABLED_SECTORS": "tech,banks"})
        self.assertEqual(self.sent, [])
        xml = form4_xml([("P", 6000, 5, day(0), 1)])  # 30 000 $
        self.run_handler(xml, sic="6022", env={"ENABLED_SECTORS": "tech,banks"})
        self.assertEqual(len(self.sent), 1)

    def test_10b5_1_sales_can_be_ignored(self):
        xml = form4_xml([("S", 60000, 10, day(0), 1)], plan="1")
        self.run_handler(xml, env={"MIN_SELL_USD": "500000", "IGNORE_10B5_1_SELLS": "true"})
        self.assertEqual(self.sent, [])
        self.run_handler(xml, env={"MIN_SELL_USD": "500000", "IGNORE_10B5_1_SELLS": "false"})
        self.assertEqual(len(self.sent), 1)

    def test_unknown_sector_is_ignored(self):
        xml = form4_xml([("P", 6000, 5, day(0), 1)])
        self.run_handler(xml, sic="5812")
        self.assertEqual(self.sent, [])


def atom_page(keys):
    entries = "".join(
        "<entry><id>%s</id><title>4 - Co (0000000001) (Issuer)</title>"
        "<updated>2026-12-04T10:00:00-05:00</updated>"
        "<link href='http://idx/%s'/></entry>" % (k, k)
        for k in keys
    )
    return "<feed xmlns='http://www.w3.org/2005/Atom'>%s</feed>" % entries


class PaginationTests(BaseTest):
    def test_stops_when_reaching_seen_entries(self):
        pages = {
            0: [f"new{i}" for i in range(100)],
            100: [f"mid{i}" for i in range(99)] + ["old0"],
            200: [f"never{i}" for i in range(100)],
        }
        calls = []

        def fake_get(url, headers):
            start = int(url.split("start=")[1].split("&")[0])
            calls.append(start)
            return mock.Mock(text=atom_page(pages[start]))

        with mock.patch.object(m, "sec_get", side_effect=fake_get):
            entries = m.fetch_feed("4", {}, {"old0"}, 5)
        self.assertEqual(calls, [0, 100])  # s'arrête à la page qui rejoint l'existant
        self.assertEqual(len(entries), 200)

    def test_single_short_page(self):
        with mock.patch.object(m, "sec_get", return_value=mock.Mock(text=atom_page(["a", "b"]))):
            self.assertEqual(len(m.fetch_feed("4", {}, set(), 5)), 2)

    def test_first_run_reads_one_page(self):
        calls = []

        def fake_get(url, headers):
            calls.append(url)
            return mock.Mock(text=atom_page([f"k{i}" for i in range(100)]))

        with mock.patch.object(m, "sec_get", side_effect=fake_get):
            m.fetch_feed("4", {}, set(), 1)
        self.assertEqual(len(calls), 1)

    def test_url_encodes_form_type(self):
        urls = []

        def fake_get(url, headers):
            urls.append(url)
            return mock.Mock(text=atom_page([]))

        with mock.patch.object(m, "sec_get", side_effect=fake_get):
            m.fetch_feed("NT 10-K", {}, set(), 1)
        self.assertIn("type=NT+10-K", urls[0])
        self.assertIn("count=100", urls[0])


class MainRetryTests(BaseTest):
    """main() : une déclaration en échec n'est jamais marquée 'vue' trop tôt."""

    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        os.environ["ENABLED_FEEDS"] = "4"
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def entries(self, keys):
        return list(ET.fromstring(atom_page(keys)).findall(
            "{http://www.w3.org/2005/Atom}entry"))

    def state(self, name):
        return json.loads(Path(".state", name).read_text())

    def preinit(self):
        Path(".state").mkdir()
        Path(".state/seen_accessions.json").write_text(json.dumps(["old"]))

    def run_main(self, handler, keys):
        with mock.patch.object(m, "fetch_feed", return_value=self.entries(keys)), \
             mock.patch.dict(m.HANDLERS, {"4": handler}):
            m.main()

    def test_first_run_initializes_without_alerting(self):
        called = []
        self.run_main(lambda ctx, e: called.append(e), ["a", "b"])
        self.assertEqual(called, [])
        self.assertEqual(set(self.state("seen_accessions.json")), {"a", "b"})

    def test_failure_is_retried_then_succeeds(self):
        self.preinit()
        calls = []

        def flaky(ctx, e):
            calls.append(e["key"])
            if len(calls) == 1:
                raise RuntimeError("SEC indisponible")

        self.run_main(flaky, ["a"])
        self.assertNotIn("a", self.state("seen_accessions.json"))
        self.assertEqual(self.state("meta.json")["attempts"], {"a": 1})

        self.run_main(flaky, ["a"])
        self.assertIn("a", self.state("seen_accessions.json"))
        self.assertEqual(self.state("meta.json")["attempts"], {})
        self.assertEqual(calls, ["a", "a"])

    def test_gives_up_after_max_attempts(self):
        self.preinit()

        def always_fails(ctx, e):
            raise RuntimeError("XML invalide")

        for _ in range(m.MAX_ATTEMPTS - 1):
            self.run_main(always_fails, ["a"])
            self.assertNotIn("a", self.state("seen_accessions.json"))
        self.run_main(always_fails, ["a"])
        self.assertIn("a", self.state("seen_accessions.json"))

    def test_retry_later_counts_as_an_attempt(self):
        self.preinit()

        def lagging(ctx, e):
            raise m.RetryLater("0001104659-26-000001")

        self.run_main(lagging, ["a"])
        self.assertEqual(self.state("meta.json")["attempts"], {"a": 1})

    def test_processes_oldest_first_and_skips_seen(self):
        self.preinit()
        order = []
        # le flux est du plus récent au plus ancien : c, b, a ; "old" déjà vu
        self.run_main(lambda ctx, e: order.append(e["key"]), ["c", "b", "a", "old"])
        self.assertEqual(order, ["a", "b", "c"])

    def test_sent_alerts_survive_between_runs(self):
        self.preinit()

        def alerting(ctx, e):
            ctx.notify("msg", "alert-1", {"alert_type": "buy", "ticker": "TST"})

        self.run_main(alerting, ["a"])
        self.assertIn("alert-1", self.state("sent_alerts.json"))
        self.run_main(alerting, ["b"])  # même identifiant d'alerte : pas de renvoi
        self.assertEqual(len(self.sent), 1)

    def test_journal_csv_is_written(self):
        self.preinit()

        def alerting(ctx, e):
            ctx.notify("msg", "alert-" + e["key"],
                       {"alert_type": "buy", "ticker": "TST", "company": "=CMD()"})

        self.run_main(alerting, ["a", "b"])
        with open("signals/journal.csv", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["company"], "'=CMD()")  # formule neutralisée
        self.assertEqual(list(rows[0].keys()), m.JOURNAL_COLUMNS)

    def test_all_feeds_failing_raises_after_saving_state(self):
        self.preinit()
        with mock.patch.object(m, "fetch_feed", side_effect=RuntimeError("down")):
            with self.assertRaises(RuntimeError):
                m.main()
        self.assertTrue(Path(".state/seen_accessions.json").exists())


class HelperTests(unittest.TestCase):
    def test_tx_epoch(self):
        self.assertIsNotNone(m.tx_epoch("2026-12-04"))
        self.assertIsNotNone(m.tx_epoch("2026-12-04-05:00"))
        self.assertIsNone(m.tx_epoch("pas une date"))
        self.assertIsNone(m.tx_epoch(""))

    def test_role_points(self):
        self.assertEqual(m.role_points("Officer (CEO)"), 2)
        self.assertEqual(m.role_points("Officer (Vice President)"), 1)
        self.assertEqual(m.role_points("Director"), 1)

    def test_signal_levels(self):
        label, _, _, pts = m.signal_level("Officer (CEO)", 300000, 10000, 20000, 2)
        self.assertEqual(label, "Fort")
        label, _, _, _ = m.signal_level("Director", 12000, 1000, None, 1)
        self.assertEqual(label, "Faible")

    def test_parse_sector_amounts(self):
        self.assertEqual(m.parse_sector_amounts("banks=25000, Energy=15000,bad"),
                         {"banks": 25000.0, "energy": 15000.0})

    def test_parse_analysis_rejects_incomplete_answers(self):
        with self.assertRaises(ValueError):
            m.parse_analysis('{"poste": "a", "taille": "b"}')
        ok = m.parse_analysis('```json\n{"poste": "a", "taille": "b", "lecture": "c"}\n```')
        self.assertEqual(ok, {"poste": "a", "taille": "b", "lecture": "c"})


def indirect_xml(rows):
    """rows : (date, actions, prix, position_après, nature du compte), tous en 'I'."""
    tx = "".join(
        "<nonDerivativeTransaction><transactionDate><value>%s</value></transactionDate>"
        "<transactionCoding><transactionCode>P</transactionCode></transactionCoding>"
        "<transactionAmounts><transactionShares><value>%s</value></transactionShares>"
        "<transactionPricePerShare><value>%s</value></transactionPricePerShare></transactionAmounts>"
        "<postTransactionAmounts><sharesOwnedFollowingTransaction><value>%s</value>"
        "</sharesOwnedFollowingTransaction></postTransactionAmounts>"
        "<ownershipNature><directOrIndirectOwnership><value>I</value></directOrIndirectOwnership>"
        "<natureOfOwnership><value>%s</value></natureOfOwnership></ownershipNature>"
        "</nonDerivativeTransaction>" % (d, sh, pr, after, nat)
        for d, sh, pr, after, nat in rows
    )
    return (
        "<ownershipDocument><aff10b5One>0</aff10b5One><issuer><issuerCik>0000111111</issuerCik>"
        "<issuerName>TestCo</issuerName><issuerTradingSymbol>TST</issuerTradingSymbol></issuer>"
        "<reportingOwner><reportingOwnerId><rptOwnerName>Alice A</rptOwnerName></reportingOwnerId>"
        "<reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle>"
        "</reportingOwnerRelationship></reportingOwner>"
        "<nonDerivativeTable>%s</nonDerivativeTable></ownershipDocument>" % tx
    )


class P0TelegramTests(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        os.environ["MIN_BUY_USD"] = "10000"

    def tearDown(self):
        for k in ENV_KEYS:
            os.environ.pop(k, None)
        for k, v in self._env.items():
            if v is not None:
                os.environ[k] = v

    def test_missing_telegram_config_refuses_to_start(self):
        with self.assertRaises(ValueError):
            m.Ctx()

    def test_missing_telegram_config_refuses_to_send(self):
        with self.assertRaises(RuntimeError):
            m.send_telegram_alert("", "", "x")

    def test_dry_run_starts_and_records_nothing(self):
        os.environ["DRY_RUN"] = "true"
        ctx = m.Ctx()
        with mock.patch.object(m, "send_telegram_alert") as send:
            ctx.notify("msg", "alert-x", {"alert_type": "buy"})
        send.assert_not_called()
        self.assertFalse(ctx.was_sent("alert-x"))
        self.assertEqual(ctx.journal_rows, [])

    def test_failed_send_is_not_recorded(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "t"
        os.environ["TELEGRAM_CHAT_ID"] = "c"
        ctx = m.Ctx()
        with mock.patch.object(m, "send_telegram_alert", side_effect=RuntimeError("down")):
            with self.assertRaises(RuntimeError):
                ctx.notify("msg", "alert-y", {"alert_type": "buy"})
        self.assertFalse(ctx.was_sent("alert-y"))
        self.assertEqual(ctx.journal_rows, [])


class P1HoldingTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.ctx = m.Ctx()

    def test_two_indirect_accounts_same_day_are_not_merged(self):
        xml = indirect_xml([(day(0), 1000, 10, 5000, "By IRA"), (day(0), 1000, 10, 9000, "By Trust")])
        _, buys, _ = m.parse_form4_xml(xml, 1000, 500000)
        self.assertEqual(len(buys), 2)
        self.assertEqual(sorted(b["nature"] for b in buys), ["By IRA", "By Trust"])
        self.assertEqual({b["owned_after"] for b in buys}, {5000.0, 9000.0})

    def test_same_shares_and_price_in_different_accounts_do_not_collide(self):
        xml = indirect_xml([(day(0), 1000, 10, 5000, "By IRA"), (day(0), 1000, 10, 9000, "By Trust")])
        _, buys, _ = m.parse_form4_xml(xml, 1000, 500000)
        for b in buys:
            m.process_buy(self.ctx, b, "0000111111", "Tech", "7372", "Software",
                          "http://x", "f", True)
        self.assertEqual(sum("Insider Buy" in s for s in self.sent), 2)
        self.assertEqual(len(self.ctx.history), 2)

    def test_direct_and_indirect_same_numbers_do_not_collide(self):
        b1 = make_buy(owner="Alice A")
        b2 = dict(make_buy(owner="Alice A"), holding="I", nature="By Trust")
        for b in (b1, b2):
            m.process_buy(self.ctx, b, "0000111111", "Tech", "7372", "Software",
                          "http://x", "f", True)
        self.assertEqual(len(self.ctx.history), 2)

    def test_missing_transaction_date_never_clusters(self):
        for owner in ("Alice A", "Bob B"):
            b = make_buy(owner=owner)
            b["date"] = ""
            m.process_buy(self.ctx, b, "0000111111", "Tech", "7372", "Software",
                          "http://x", "f", True)
        self.assertFalse(any("Achats groupés" in s.split("\n")[0] for s in self.sent))

    def test_alert_shows_holding(self):
        b = dict(make_buy(), holding="I", nature="By Trust")
        m.process_buy(self.ctx, b, "0000111111", "Tech", "7372", "Software",
                      "http://x", "f", True)
        self.assertIn("indirecte (By Trust)", self.sent[0])


class P1HandlerTests(BaseTest):
    def test_form4_without_xml_is_retried(self):
        ctx = m.Ctx()
        with mock.patch.object(m, "find_xml_url", return_value=None):
            with self.assertRaises(m.RetryLater):
                m.handle_form4(ctx, {"filing_url": "http://idx", "updated": ""})

    def test_form144_without_xml_is_retried(self):
        ctx = m.Ctx()
        with mock.patch.object(m, "find_xml_url", return_value=None):
            with self.assertRaises(m.RetryLater):
                m.handle_form144(ctx, {"filing_url": "http://idx",
                                       "title": "144 - Foo (0000012345) (Subject)"})

    def test_8k_missing_items_is_retried_not_marked_empty(self):
        ctx = m.Ctx()
        data = {"sic": "7372", "sicDescription": "Software", "name": "Foo", "tickers": ["FOO"],
                "filings": {"recent": {"accessionNumber": ["0001104659-26-000001"],
                                       "filingDate": ["2026-12-04"]}}}
        e = {"id": "urn:tag:sec.gov,2008:accession-number=0001104659-26-000001",
             "title": "8-K - Foo (0000012345) (Filer)",
             "filing_url": "http://x/0001104659-26-000001-index.htm", "key": "k"}
        with mock.patch.object(m, "fetch_submissions", return_value=data):
            with self.assertRaises(m.RetryLater):
                m.handle_8k(ctx, e)
        self.assertEqual(self.sent, [])


class P1PendingPaginationTests(BaseTest):
    def test_pending_entry_beyond_a_seen_page_is_reached(self):
        pages = {
            0: [f"n{i}" for i in range(99)] + ["old0"],
            100: [f"m{i}" for i in range(99)] + ["pend"],
        }
        calls = []

        def fake_get(url, headers):
            start = int(url.split("start=")[1].split("&")[0])
            calls.append(start)
            return mock.Mock(text=atom_page(pages.get(start, [])))

        with mock.patch.object(m, "sec_get", side_effect=fake_get):
            entries = m.fetch_feed("4", {}, {"old0"}, 5, pending={"pend"})
        keys = [m.parse_entry(en)["key"] for en in entries]
        self.assertIn("pend", keys)
        self.assertIn(100, calls)


class P1MainTests(BaseTest):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        os.environ["ENABLED_FEEDS"] = "4"
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def entries(self, keys):
        return list(ET.fromstring(atom_page(keys)).findall("{http://www.w3.org/2005/Atom}entry"))

    def state(self, name):
        return json.loads(Path(".state", name).read_text())

    def preinit(self, meta=None):
        Path(".state").mkdir()
        Path(".state/seen_accessions.json").write_text(json.dumps(["old"]))
        if meta is not None:
            Path(".state/meta.json").write_text(json.dumps(meta))

    def run_main(self, handler, keys, env=None):
        os.environ.update(env or {})
        with mock.patch.object(m, "fetch_feed", return_value=self.entries(keys)), \
             mock.patch.dict(m.HANDLERS, {"4": handler}):
            m.main()

    def test_abandoned_filing_goes_to_dead_letter_and_alerts(self):
        self.preinit(meta={"initialized_feeds": ["4"], "attempts": {"a": m.MAX_ATTEMPTS - 1}})

        def boom(ctx, e):
            raise RuntimeError("XML invalide")

        self.run_main(boom, ["a"])
        dead = self.state("dead_letter.json")
        self.assertEqual(dead[0]["key"], "a")
        self.assertEqual(dead[0]["attempts"], m.MAX_ATTEMPTS)
        self.assertTrue(any("Déclaration abandonnée" in s for s in self.sent))
        self.assertIn("a", self.state("seen_accessions.json"))

    def test_replay_reprocesses_a_seen_filing(self):
        self.preinit()
        calls = []
        self.run_main(lambda ctx, e: calls.append(e["key"]), ["old"], env={"REPLAY_KEYS": "old"})
        self.assertEqual(calls, ["old"])


class PEDRegressionTests(BaseTest):
    """Régression sur le Form 4 réel de PEDEVCO (fixture tests/fixtures/section16_ped.xml)."""
    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "section16_ped.xml"
    ACCESSION = "0001654954-26-010388"

    def setUp(self):
        super().setUp()
        self.xml = self.FIXTURE.read_text(encoding="utf-8")
        self.ctx = m.Ctx()

    def parse(self):
        _, buys, sells = m.parse_form4_xml(self.xml, 10000, 500000, accession=self.ACCESSION)
        self.assertEqual(len(buys), 1)
        self.assertEqual(sells, [])
        return buys[0]

    def test_parse_matches_manual_reading_of_the_xml(self):
        b = self.parse()
        self.assertEqual(b["ticker"], "PED")
        self.assertEqual(b["date"], "2026-12-03")
        self.assertEqual(b["shares"], 2000)
        self.assertAlmostEqual(b["price"], 9.5)
        self.assertAlmostEqual(b["total_usd"], 19000)
        self.assertEqual(b["holding"], "I")
        self.assertIn("Roth IRA", b["nature"])
        self.assertEqual(b["owned_after"], 4000)  # position après sur le compte Roth
        self.assertEqual(b["accession"], self.ACCESSION)

    def test_total_position_includes_the_direct_holding(self):
        b = self.parse()
        self.assertTrue(b["total_known"])
        self.assertEqual(b["total_after"], 60695)   # 56 695 directes + 4 000 Roth
        self.assertEqual(b["total_before"], 58695)  # avant l'achat de 2 000
        self.assertAlmostEqual(b["total_pct"], 2000 / 58695 * 100, places=3)

    def test_score_uses_total_position_not_the_roth_account(self):
        b = self.parse()
        level, _, _, pts = m.signal_level(
            b["role"], b["total_usd"], b["shares"], None, 1, position_pct=b["total_pct"]
        )
        self.assertEqual(pts, 2)          # rôle CEO seulement ; position +3 % ; montant < 50 000 $
        self.assertEqual(level, "Faible")

    def test_alert_shows_total_and_account_variation(self):
        b = self.parse()
        m.process_buy(self.ctx, b, "0001141197", "Biopharma / Santé", "2834", "x",
                      "http://x/section16.xml", "f", True)
        msg = self.sent[0]
        self.assertIn("+3.4 % brut", msg)
        self.assertIn("+3.4 % net", msg)
        self.assertIn("+100 % de cette détention", msg)
        self.assertIn("indirecte (Held in a Roth IRA", msg)
        self.assertIn("Faible", msg)
        self.assertNotIn("Moyen", msg)


class PEDSaleTests(BaseTest):
    """Même XML PED, transformé en vente de 2 000 actions sur le compte Roth."""
    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "section16_ped.xml"

    def setUp(self):
        super().setUp()
        xml = self.FIXTURE.read_text(encoding="utf-8")
        for old, new in [
            ("<transactionCode>P</transactionCode>", "<transactionCode>S</transactionCode>"),
            ("<value>A</value>", "<value>D</value>"),
            ("<value>4000</value>", "<value>2000</value>"),
        ]:
            assert xml.count(old) == 1, old
            xml = xml.replace(old, new)
        self.xml = xml
        self.ctx = m.Ctx()

    def test_sale_position_uses_total(self):
        _, buys, sells = m.parse_form4_xml(self.xml, 10000, 1000)
        self.assertEqual(buys, [])
        s = sells[0]
        self.assertEqual(s["total_before"], 60695)  # 58 695 + 2 000 vendus
        self.assertAlmostEqual(s["total_pct"], 2000 / 60695 * 100, places=3)

    def test_sale_alert_shows_total_and_account_share(self):
        _, _, sells = m.parse_form4_xml(self.xml, 10000, 1000)
        m.send_sell_alert(self.ctx, sells[0], "0001141197", "Biopharma / Santé", "2834", "x",
                          "http://x/section16.xml", "f")
        msg = self.sent[0]
        self.assertIn("3.3 % du total", msg)
        self.assertIn("50 % vendus", msg)
        self.assertIn("indirecte (Held in a Roth IRA", msg)


def tx_block(code, ad, date, shares, price, after, holding, nature="", title="Common Stock"):
    return (
        "<nonDerivativeTransaction><securityTitle><value>%s</value></securityTitle>"
        "<transactionDate><value>%s</value></transactionDate>"
        "<transactionCoding><transactionCode>%s</transactionCode></transactionCoding>"
        "<transactionAmounts><transactionShares><value>%s</value></transactionShares>"
        "<transactionPricePerShare><value>%s</value></transactionPricePerShare>"
        "<transactionAcquiredDisposedCode><value>%s</value></transactionAcquiredDisposedCode>"
        "</transactionAmounts><postTransactionAmounts><sharesOwnedFollowingTransaction>"
        "<value>%s</value></sharesOwnedFollowingTransaction></postTransactionAmounts>"
        "<ownershipNature><directOrIndirectOwnership><value>%s</value></directOrIndirectOwnership>"
        "<natureOfOwnership><value>%s</value></natureOfOwnership></ownershipNature>"
        "</nonDerivativeTransaction>" % (title, date, code, shares, price, ad, after, holding, nature)
    )


def doc_xml(tx, holdings=""):
    return (
        "<ownershipDocument><aff10b5One>0</aff10b5One><issuer><issuerCik>0000111111</issuerCik>"
        "<issuerName>TestCo</issuerName><issuerTradingSymbol>TST</issuerTradingSymbol></issuer>"
        "<reportingOwner><reportingOwnerId><rptOwnerName>Alice A</rptOwnerName></reportingOwnerId>"
        "<reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle>"
        "</reportingOwnerRelationship></reportingOwner>"
        "<nonDerivativeTable>%s%s</nonDerivativeTable></ownershipDocument>" % (tx, holdings)
    )


class SecurityTitleTests(BaseTest):
    def test_two_classes_are_not_grouped_together(self):
        xml = doc_xml(
            tx_block("P", "A", day(0), 1000, 10, 5000, "I", "By Trust", "Common Stock")
            + tx_block("P", "A", day(0), 1000, 10, 9000, "I", "By Trust", "Preferred Stock")
        )
        _, buys, _ = m.parse_form4_xml(xml, 1000, 500000, accession="0001-26-000001")
        self.assertEqual(len(buys), 2)
        self.assertEqual(sorted(b["security_title"] for b in buys),
                         ["Common Stock", "Preferred Stock"])

    def test_total_position_is_not_computed_across_classes(self):
        holdings = (
            "<nonDerivativeHolding><securityTitle><value>Preferred Stock</value></securityTitle>"
            "<postTransactionAmounts><sharesOwnedFollowingTransaction><value>500</value>"
            "</sharesOwnedFollowingTransaction></postTransactionAmounts><ownershipNature>"
            "<directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>"
            "</ownershipNature></nonDerivativeHolding>"
        )
        xml = doc_xml(tx_block("P", "A", day(0), 1000, 10, 5000, "D"), holdings)
        _, buys, _ = m.parse_form4_xml(xml, 1000, 500000)
        self.assertFalse(buys[0]["total_known"])
        self.assertIsNone(buys[0]["total_pct"])


class SellIdentifierTests(BaseTest):
    def test_identical_sales_in_two_accounts_both_alert(self):
        xml = doc_xml(
            tx_block("S", "D", day(0), 1000, 10, 5000, "I", "By IRA")
            + tx_block("S", "D", day(0), 1000, 10, 9000, "I", "By Trust")
        )
        ctx = m.Ctx()
        _, _, sells = m.parse_form4_xml(xml, 1000, 1000, accession="0001-26-000002")
        self.assertEqual(len(sells), 2)
        for s in sells:
            m.send_sell_alert(ctx, s, "0000111111", "Tech", "7372", "x", "http://x", "f")
        self.assertEqual(len(self.sent), 2)


class DryRunStateTests(P1MainTests):
    def test_dry_run_does_not_consume_the_filing(self):
        self.preinit()
        before = Path(".state/seen_accessions.json").read_text()

        def alerting(ctx, e):
            ctx.notify("msg", "alert-" + e["key"], {"alert_type": "buy"})

        self.run_main(alerting, ["a"], env={"DRY_RUN": "true"})
        self.assertEqual(self.sent, [])
        self.assertEqual(Path(".state/seen_accessions.json").read_text(), before)
        os.environ.pop("DRY_RUN", None)
        self.run_main(alerting, ["a"], env={"DRY_RUN": ""})
        self.assertEqual(len(self.sent), 1)

    def test_pending_is_passed_only_to_its_own_feed(self):
        self.preinit(meta={"initialized_feeds": ["4"], "attempts": {"x": 1},
                           "pending_form": {"x": "8-K"}})
        captured = []

        def fake(form, headers, seen, max_pages=None, pending=None, frontier=None, info=None):
            captured.append((form, set(pending or ())))
            return []

        with mock.patch.object(m, "fetch_feed", side_effect=fake):
            m.main()
        self.assertEqual(captured, [("4", set())])


class BacklogTests(BaseTest):
    def test_600_filings_are_all_reached_over_several_runs(self):
        keys = [f"k{i}" for i in range(600)]  # k0 = le plus récent

        def fake_get(url, headers):
            start = int(url.split("start=")[1].split("&")[0])
            return mock.Mock(text=atom_page(keys[start:start + m.PAGE_SIZE]))

        seen: set = set()
        frontier = None
        runs = 0
        with mock.patch.object(m, "sec_get", side_effect=fake_get):
            while runs < 5:
                runs += 1
                info: dict = {}
                entries = m.fetch_feed("4", {}, seen, m.MAX_PAGES,
                                       frontier=frontier, info=info)
                seen.update(m.parse_entry(en)["key"] for en in entries)
                frontier = info.get("frontier")
                if frontier is None:
                    break
        self.assertEqual(seen, set(keys))
        self.assertLessEqual(runs, 2)


class HttpAndStateTests(unittest.TestCase):
    def test_429_is_retried_then_succeeds(self):
        ok = mock.Mock(status_code=200)
        ok.raise_for_status = lambda: None
        limited = mock.Mock(status_code=429, headers={"Retry-After": "1"})
        with mock.patch.object(m.requests, "get", side_effect=[limited, ok]) as get, \
             mock.patch.object(m.time, "sleep"):
            resp = m.sec_get("http://x", {})
        self.assertIs(resp, ok)
        self.assertEqual(get.call_count, 2)

    def test_corrupt_state_is_kept_and_never_reset_silently(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "seen.json"
            path.write_text("{pas du json")
            with self.assertRaises(RuntimeError):
                m.load_json_file(path, [])
            self.assertTrue((Path(d) / "seen.json.corrupt").exists())
            with self.assertRaises(RuntimeError):  # toujours bloqué tant que ce n'est pas corrigé
                m.load_json_file(path, [])


class UniformRetryTests(BaseTest):
    def test_nt_without_cik_is_retried(self):
        with self.assertRaises(m.RetryLater):
            m.handle_nt(m.Ctx(), {"title": "NT 10-K - Foo", "filing_url": "x", "id": ""})

    def test_8k_without_cik_is_retried(self):
        with self.assertRaises(m.RetryLater):
            m.handle_8k(m.Ctx(), {"title": "8-K - Foo", "id": "urn:0001104659-26-000001",
                                  "filing_url": "x"})

    def test_form144_without_value_is_retried(self):
        xml = ("<edgarSubmission><formData><issuerInfo><issuerCik>0000012345</issuerCik>"
               "</issuerInfo></formData></edgarSubmission>")
        with mock.patch.object(m, "find_xml_url", return_value="http://x/f.xml"), \
             mock.patch.object(m, "sec_get", return_value=mock.Mock(text=xml)):
            with self.assertRaises(m.RetryLater):
                m.handle_form144(m.Ctx(), {"filing_url": "http://idx",
                                           "title": "144 - Foo (0000012345) (Subject)"})


class WrongFormTests(BaseTest):
    def test_entry_of_another_form_in_a_feed_is_skipped(self):
        xml_feed = (
            "<feed xmlns='http://www.w3.org/2005/Atom'>"
            "<entry><id>k-497k</id><title>497K - Fidelity Fund (0001898391) (Filer)</title>"
            "<updated>2026-12-08T08:27:58-05:00</updated>"
            "<link href='http://idx/k-497k'/></entry></feed>"
        )
        handled = []
        seen = []
        with mock.patch.object(m, "fetch_feed", return_value=list(
                ET.fromstring(xml_feed).findall("{http://www.w3.org/2005/Atom}entry"))), \
             mock.patch.dict(m.HANDLERS, {"4": lambda ctx, e: handled.append(e["key"])}), \
             tempfile.TemporaryDirectory() as d:
            cwd = os.getcwd()
            os.chdir(d)
            try:
                Path(".state").mkdir()
                Path(".state/seen_accessions.json").write_text(json.dumps(["old"]))
                os.environ["ENABLED_FEEDS"] = "4"
                m.main()
                seen = json.loads(Path(".state/seen_accessions.json").read_text())
            finally:
                os.chdir(cwd)
        self.assertEqual(handled, [])
        self.assertIn("k-497k", seen)


class XmlLookupTests(BaseTest):
    def test_rendered_only_index_resolves_to_raw_xml(self):
        html_index = ('<a href="/Archives/edgar/data/1898391/000189839126000200/'
                      'xslF345X05/wk-form4_1.xml">wk-form4_1.xml</a>')
        with mock.patch.object(m, "sec_get", return_value=mock.Mock(text=html_index)):
            url = m.find_xml_url("https://www.sec.gov/x-index.htm", {})
        self.assertEqual(url, "https://www.sec.gov/Archives/edgar/data/1898391/"
                              "000189839126000200/wk-form4_1.xml")

    def test_raw_xml_is_preferred_over_rendered(self):
        html_index = ('<a href="/a/xslF345X05/rendered.xml">r</a>'
                      '<a href="/a/raw.xml">raw</a>')
        with mock.patch.object(m, "sec_get", return_value=mock.Mock(text=html_index)):
            self.assertEqual(m.find_xml_url("https://www.sec.gov/x-index.htm", {}),
                             "https://www.sec.gov/a/raw.xml")


class ContextTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.ctx = m.Ctx()

    def buy(self, owner, days_ago, total=50000.0, role="Officer (CEO)"):
        b = make_buy(owner=owner, total=total, date=day(-days_ago), role=role)
        m.process_buy(self.ctx, b, "0000111111", "Biopharma / Santé", "2834", "x",
                      "http://x/f.xml", "f", True)
        return b

    def test_other_insider_buying_is_cited_by_name(self):
        self.buy("Alice A", 2)
        lines = m.insider_context(self.ctx, "0000111111", m.norm("Bob B"),
                                  time.time(), "bob-sig")
        self.assertTrue(any("Alice A" in l and "1 autre" in l for l in lines))

    def test_previous_operation_of_same_insider_is_dated(self):
        self.buy("Alice A", 10)
        lines = m.insider_context(self.ctx, "0000111111", m.norm("Alice A"),
                                  time.time(), "new-sig")
        # Le nombre de jours dépend de l'heure d'exécution (transaction à midi UTC)
        self.assertTrue(any(("9 jours avant" in l or "10 jours avant" in l) for l in lines))

    def test_first_operation_is_stated(self):
        lines = m.insider_context(self.ctx, "0000111111", m.norm("Zoe Z"),
                                  time.time(), "x")
        self.assertTrue(any("Aucune opération antérieure" in l for l in lines))
        self.assertTrue(any("Aucun autre achat" in l for l in lines))

    def test_alert_shows_antecedents_block(self):
        self.buy("Alice A", 3)
        self.sent.clear()
        self.buy("Bob B", 0)
        msg = self.sent[0]
        self.assertIn("📚 <b>Antécédents</b>", msg)
        self.assertIn("Alice A", msg)

    def test_sell_is_recorded_for_later_context(self):
        xml = (
            "<ownershipDocument><aff10b5One>0</aff10b5One><issuer><issuerCik>0000111111</issuerCik>"
            "<issuerName>TestCo</issuerName><issuerTradingSymbol>TST</issuerTradingSymbol></issuer>"
            "<reportingOwner><reportingOwnerId><rptOwnerName>Carol C</rptOwnerName></reportingOwnerId>"
            "<reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>CFO</officerTitle>"
            "</reportingOwnerRelationship></reportingOwner><nonDerivativeTable>"
            "<nonDerivativeTransaction><transactionDate><value>%s</value></transactionDate>"
            "<transactionCoding><transactionCode>S</transactionCode></transactionCoding>"
            "<transactionAmounts><transactionShares><value>60000</value></transactionShares>"
            "<transactionPricePerShare><value>10</value></transactionPricePerShare>"
            "</transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"
        ) % day(-1)
        _, _, sells = m.parse_form4_xml(xml, 10000, 500000, accession="0001-26-000009")
        m.send_sell_alert(self.ctx, sells[0], "0000111111", "Biopharma / Santé", "2834", "x",
                          "http://x", "f")
        self.assertEqual([e["kind"] for e in self.ctx.events], ["sell"])
        self.buy("Bob B", 0)
        self.assertIn("1 vente", self.sent[-1])


class PriceContextTests(BaseTest):
    def test_no_key_means_no_price_call(self):
        os.environ.pop("FINNHUB_API_KEY", None)
        ctx = m.Ctx()
        with mock.patch.object(m.requests, "get") as get:
            self.assertIsNone(m.price_context(ctx, "TST"))
        get.assert_not_called()

    def test_price_and_52_week_high(self):
        os.environ["FINNHUB_API_KEY"] = "k"
        ctx = m.Ctx()
        quote = mock.Mock(); quote.json.return_value = {"c": 2.30}
        metric = mock.Mock(); metric.json.return_value = {"metric": {"52WeekHigh": 3.5}}
        with mock.patch.object(m.requests, "get", side_effect=[quote, metric]):
            p = m.price_context(ctx, "NTHI")
        self.assertEqual(p, {"price": 2.30, "high52": 3.5})
        self.assertIn("-34 % vs plus haut 52 semaines", m.price_line(p))
        os.environ.pop("FINNHUB_API_KEY", None)

    def test_failure_returns_none_without_breaking(self):
        os.environ["FINNHUB_API_KEY"] = "k"
        ctx = m.Ctx()
        with mock.patch.object(m.requests, "get", side_effect=RuntimeError("down")):
            self.assertIsNone(m.price_context(ctx, "TST"))
        os.environ.pop("FINNHUB_API_KEY", None)


class PromptTests(unittest.TestCase):
    def test_facts_carry_antecedents_and_price(self):
        b = make_buy()
        facts = m.buy_facts(b, "Tech", ["Aucun autre achat."], {"price": 2.3, "high52": 3.5})
        self.assertEqual(facts["antecedents"], ["Aucun autre achat."])
        self.assertEqual(facts["cours_actuel"], 2.3)
        self.assertIn("prix_achat_par_action", facts)

    def test_prompt_separates_purchase_price_from_market_price(self):
        self.assertIn("prix_achat_par_action", m.ANALYSIS_PROMPT)
        self.assertIn("cours_actuel", m.ANALYSIS_PROMPT)
        self.assertIn("non disponible", m.ANALYSIS_PROMPT)


class EarningsItemTests(BaseTest):
    def test_earnings_8k_is_watched_by_default(self):
        os.environ.pop("WATCH_8K_ITEMS", None)
        ctx = m.Ctx()
        for item in ("2.02", "1.01", "2.01"):
            self.assertIn(item, ctx.watch_items)

    def test_earnings_8k_sends_an_alert(self):
        ctx = m.Ctx()
        data = {"sic": "7372", "sicDescription": "Software", "name": "SailPoint", "tickers": ["SAIL"],
                "filings": {"recent": {"accessionNumber": ["0001104659-26-000001"],
                                       "items": ["2.02,9.01"], "filingDate": ["2026-12-08"]}}}
        e = {"id": "urn:tag:sec.gov,2008:accession-number=0001104659-26-000001",
             "title": "8-K - SailPoint (0000012345) (Filer)",
             "filing_url": "http://x/0001104659-26-000001-index.htm", "key": "k"}
        with mock.patch.object(m, "fetch_submissions", return_value=data):
            m.handle_8k(ctx, e)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("2.02", self.sent[0])
        self.assertIn("Résultats financiers publiés", self.sent[0])


def synthetic_bars(n, start=100.0, step=0.0, first="2026-09-01"):
    base = datetime.strptime(first, "%Y-%m-%d")
    out = []
    price = start
    d = base
    while len(out) < n:
        if d.weekday() < 5:
            out.append((d.strftime("%Y-%m-%d"), round(price, 4)))
            price *= (1 + step)
        d += timedelta(days=1)
    return out


class OutcomeTests(BaseTest):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def test_outcome_is_excess_over_spy(self):
        tick = synthetic_bars(80, start=100, step=0.01)      # +1 % par jour
        spy = synthetic_bars(80, start=100, step=0.0)        # plat
        alert_date = tick[10][0]
        ctx = m.Ctx()
        ctx.pending_outcomes = [{"alert_id": "a1", "alert_type": "buy", "ticker": "TST",
                                 "alert_date": alert_date, "signal": "Moyen",
                                 "signal_points": 4, "score_version": "v5", "done": {}}]
        series = {"TST": tick, "SPY": spy}
        with mock.patch.object(m, "fetch_daily_bars", side_effect=lambda sym: series[sym]):
            m.update_outcomes(ctx, tick[70][0])
        with open(m.OUTCOMES_FILE, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        row5 = next(r for r in rows if r["horizon_days"] == "5")
        self.assertAlmostEqual(float(row5["ret_pct"]), (tick[15][1] / tick[10][1] - 1) * 100, places=1)
        self.assertAlmostEqual(float(row5["spy_ret_pct"]), 0.0, places=2)
        self.assertGreater(float(row5["excess_pct"]), 4.0)

    def test_stays_pending_until_all_horizons_are_known(self):
        tick = synthetic_bars(12)
        spy = synthetic_bars(12)
        ctx = m.Ctx()
        ctx.pending_outcomes = [{"alert_id": "a2", "alert_type": "buy", "ticker": "TST",
                                 "alert_date": tick[2][0], "signal": "", "signal_points": "",
                                 "score_version": "v5", "done": {}}]
        series = {"TST": tick, "SPY": spy}
        with mock.patch.object(m, "fetch_daily_bars", side_effect=lambda sym: series[sym]):
            m.update_outcomes(ctx, tick[-1][0])
        self.assertEqual(len(ctx.pending_outcomes), 1)
        self.assertEqual(set(ctx.pending_outcomes[0]["done"]), {"5"})

    def test_daily_gate_limits_calls(self):
        ctx = m.Ctx()
        ctx.pending_outcomes = [{"alert_id": "a3", "alert_type": "buy", "ticker": "TST",
                                 "alert_date": "2026-12-01", "done": {}}]
        ctx.outcomes_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")  # déjà fait aujourd'hui
        with mock.patch.object(m, "update_outcomes") as upd:
            m.maybe_update_outcomes(ctx)
        upd.assert_not_called()

    def test_notify_queues_an_outcome_to_follow(self):
        ctx = m.Ctx()
        ctx.notify("msg", "alert-z", {"alert_type": "buy", "ticker": "TST", "signal": "Fort",
                                      "signal_points": 6})
        self.assertEqual(len(ctx.pending_outcomes), 1)
        self.assertEqual(ctx.pending_outcomes[0]["ticker"], "TST")

    def test_old_journal_header_is_kept_aside(self):
        Path("signals").mkdir()
        Path("signals/journal.csv").write_text("detected_at,ticker\n2026-01-01,OLD\n", encoding="utf-8")
        m.append_journal([{"detected_at": "2026-12-08", "ticker": "NEW", "alert_type": "buy"}])
        self.assertTrue(list(Path("signals").glob("journal_ancien_*.csv")))
        text = Path("signals/journal.csv").read_text(encoding="utf-8")
        self.assertTrue(text.splitlines()[0].startswith("detected_at,alert_type,ticker"))
        self.assertIn("NEW", text)



class DailyBarsParsingTests(unittest.TestCase):
    def test_daily_bars_parsing_skips_bad_lines(self):
        csv_text = ("Date,Open,High,Low,Close,Volume\n"
                    "2026-12-02,1,1,1,2.5,100\n"
                    "2026-12-01,1,1,1,2.0,100\n"
                    "2026-12-03,1,1,1,N/D,100\n")
        with mock.patch.object(m.requests, "get", return_value=mock.Mock(text=csv_text)):
            bars = m.fetch_daily_bars("sail")
        self.assertEqual(bars, [("2026-12-01", 2.0), ("2026-12-02", 2.5)])


class ScoringV6Tests(BaseTest):
    def test_director_alone_scores_one_point(self):
        self.assertEqual(m.role_points("Director"), 1)
        self.assertEqual(m.role_points("Director, Officer (CEO)"), 2)

    def test_million_tier_scores_three(self):
        label, _, _, pts = m.signal_level("Director", 4_890_000, None, None, 1)
        self.assertEqual(pts, 4)  # administrateur +1, très gros montant +3
        self.assertEqual(label, "Moyen")

    def test_joint_filing_uses_the_account_position(self):
        ctx = m.Ctx()
        b = {"company": "CrescentBio", "ticker": "CBIO", "owner": "Fund A / Fund B",
             "role": "Déclaration conjointe (attribution ambiguë)",
             "shares": 454545.0, "price": 22.0, "total_usd": 9999990.0, "date": day(0),
             "owned_after": 3949545.0, "plan_10b5_1": False, "lines": 1,
             "holding": "I", "nature": "By Fund B", "accession": "",
             "total_pct": None, "total_before": None, "total_after": None,
             "total_known": False}
        m.process_buy(ctx, b, "0000111111", "Biopharma / Santé", "2834", "x",
                      "http://x", "f", True)
        msg = self.sent[0]
        self.assertIn("+13.0 % de cette détention", msg)
        self.assertIn("Moyen", msg)
        self.assertIn("possible placement privé", msg)

    def test_private_placement_heuristic(self):
        self.assertTrue(m.looks_private_placement(22.0, 9999990.0))
        self.assertFalse(m.looks_private_placement(4.89, 4890000.0))


class AnalysisCheckTests(unittest.TestCase):
    FACTS = {"montant_usd": 78878, "actions": 34280, "variation": "+1.0 % du total",
             "antecedents": ["Aucun autre achat de cette société sur les 30 derniers jours."]}

    def test_good_answer_passes(self):
        ok = {"poste": "Dirigeant : Director.",
              "taille": "Achat de 78 878 $, soit +1 % du total.",
              "lecture": "Aucun autre achat sur les 30 derniers jours."}
        self.assertEqual(m.validate_analysis(ok, self.FACTS), [])

    def test_invented_number_is_rejected(self):
        bad = {"poste": "x", "taille": "Achat de 78 878 $, soit +27 % du total.", "lecture": "y"}
        self.assertTrue(any("27" in p for p in m.validate_analysis(bad, self.FACTS)))

    def test_million_rounding_is_accepted(self):
        facts = {"montant_usd": 4890000}
        self.assertEqual(m.validate_analysis({"poste": "a", "taille": "Achat de 4,89 M $.",
                                              "lecture": "b"}, facts), [])

    def test_forbidden_claim_is_rejected(self):
        bad = {"poste": "a", "taille": "b",
               "lecture": "Cet achat reflète un engagement personnel fort."}
        self.assertTrue(any("engagement" in p for p in m.validate_analysis(bad, self.FACTS)))

    def test_forbidden_word_allowed_if_it_is_in_the_facts(self):
        facts = dict(self.FACTS, note="accès aux décisions")
        bad = {"poste": "a", "taille": "b", "lecture": "accès aux décisions"}
        self.assertEqual(m.validate_analysis(bad, facts), [])

    def test_rejected_answer_falls_back_to_next_model(self):
        os.environ["GROQ_API_KEY"] = "k"
        bad = '{"poste": "x", "taille": "+99 %", "lecture": "y"}'
        good = '{"poste": "Dirigeant", "taille": "+1 %", "lecture": "ok"}'
        with mock.patch.object(m, "_ask_groq", side_effect=[bad, good]), \
             mock.patch.object(m, "_ask_gemini", side_effect=RuntimeError("off")):
            out = m.analyze_buy({"variation": "+1 %"})
        os.environ.pop("GROQ_API_KEY", None)
        self.assertEqual(out["taille"], "+1 %")


class AnalysisRelaxedTests(unittest.TestCase):
    def test_small_counts_are_not_flagged(self):
        facts = {"antecedents": ["Aucun achat."]}
        out = {"poste": "a", "taille": "1 autre initié et 2 achats.", "lecture": "b"}
        self.assertEqual(m.validate_analysis(out, facts), [])

    def test_single_words_no_longer_block_factual_text(self):
        facts = {"montant_usd": 78878}
        out = {"poste": "Dirigeant : Director.", "taille": "Achat de 78 878 $.",
               "lecture": "Le titre a eu une hausse de 5 % sur la période."}
        self.assertFalse(any("hausse" in p for p in m.validate_analysis(out, facts)))

    def test_computed_gap_to_52_week_high_is_available(self):
        b = make_buy()
        facts = m.buy_facts(b, "Tech", [], {"price": 4.73, "high52": 7.66})
        self.assertEqual(facts["ecart_au_plus_haut_52_semaines_pct"], -38.3)
        out = {"poste": "a", "taille": "b",
               "lecture": "Le cours est à -38.3 % de son plus haut sur 52 semaines."}
        self.assertEqual(m.validate_analysis(out, facts), [])

    def test_real_claim_phrases_are_still_blocked(self):
        out = {"poste": "a", "taille": "b", "lecture": "Ce titre va monter."}
        self.assertTrue(any("va monter" in p for p in m.validate_analysis(out, {})))


class TotalWithoutHoldingsTests(BaseTest):
    def test_total_comes_from_transaction_lines_when_no_holdings_table(self):
        xml = doc_xml(tx_block("S", "D", day(0), 97824, 300.13, 10074, "D"))
        _, _, sells = m.parse_form4_xml(xml, 1000, 1000)
        s0 = sells[0]
        self.assertTrue(s0["total_known"])
        self.assertEqual(s0["total_after"], 10074)
        self.assertEqual(s0["total_before"], 10074 + 97824)
        self.assertAlmostEqual(s0["total_pct"], 97824 / (10074 + 97824) * 100, places=3)


def holding_row(shares, nature):
    return ("<nonDerivativeHolding><securityTitle><value>Common Stock</value></securityTitle>"
            "<postTransactionAmounts><sharesOwnedFollowingTransaction><value>%s</value>"
            "</sharesOwnedFollowingTransaction></postTransactionAmounts><ownershipNature>"
            "<directOrIndirectOwnership><value>I</value></directOrIndirectOwnership>"
            "<natureOfOwnership><value>%s</value></natureOfOwnership></ownershipNature>"
            "</nonDerivativeHolding>") % (shares, nature)


class ExerciseThenSaleTests(BaseTest):
    def test_exercise_then_sale_with_trust_holdings(self):
        holdings = "".join(holding_row(v, "Trust") for v in (30252, 30253, 30253, 30252))
        tx = (tx_block("M", "A", day(0), 97824, 3.74, 107898, "D")
              + tx_block("S", "D", day(0), 97824, 300.13, 10074, "D"))
        _, _, sells = m.parse_form4_xml(doc_xml(tx, holdings), 1000, 1000, accession="x")
        s0 = sells[0]
        self.assertEqual(s0["total_after"], 10074)            # détention directe après vente
        self.assertEqual(s0["total_before"], 107898)          # juste avant la vente (après exercice)
        self.assertAlmostEqual(s0["total_pct"], 97824 / 107898 * 100, places=2)
        self.assertEqual(s0["indirect_total"], 121010)        # fiducies, séparées
        self.assertEqual(s0["exercised_shares"], 97824)
        self.assertEqual(s0["exercised_price"], 3.74)

    def test_same_label_accounts_are_summed_not_overwritten(self):
        holdings = holding_row(1000, "Trust") + holding_row(2000, "Trust")
        tx = tx_block("S", "D", day(0), 500, 10, 4000, "I", "Other")
        _, _, sells = m.parse_form4_xml(doc_xml(tx, holdings), 1000, 1000)
        self.assertEqual(sells[0]["total_after"], 4000 + 3000)

    def test_remaining_position_is_the_total_after_sale(self):
        holdings = holding_row(1000, "Trust")
        tx = (tx_block("M", "A", day(0), 5000, 3.74, 6000, "D")
              + tx_block("S", "D", day(0), 5000, 300, 1000, "D"))
        _, _, sells = m.parse_form4_xml(doc_xml(tx, holdings), 1000, 1000, accession="z")
        ctx = m.Ctx()
        m.send_sell_alert(ctx, sells[0], "0000111111", "Tech", "7372", "x", "http://x", "f")
        self.assertIn("il lui reste 1,000 actions au total", self.sent[0])
        self.assertNotIn("-3,000", self.sent[0])

    def test_sale_alert_mentions_exercise(self):
        holdings = holding_row(1000, "Trust")
        tx = (tx_block("M", "A", day(0), 5000, 3.74, 6000, "D")
              + tx_block("S", "D", day(0), 5000, 300, 1000, "D"))
        _, _, sells = m.parse_form4_xml(doc_xml(tx, holdings), 1000, 1000, accession="y")
        ctx = m.Ctx()
        m.send_sell_alert(ctx, sells[0], "0000111111", "Tech", "7372", "x", "http://x", "f")
        self.assertIn("exercice d'options puis vente", self.sent[0])
        self.assertIn("3.74 $", self.sent[0])


class SellTypeTests(BaseTest):
    def sells(self, tx):
        _, _, sells = m.parse_form4_xml(doc_xml(tx, holding_row(1000, "Trust")), 1000, 1000)
        return sells

    def test_sale_right_after_exercise_is_classified(self):
        tx = (tx_block("M", "A", day(0), 5000, 3.74, 6000, "D")
              + tx_block("S", "D", day(0), 5000, 300, 1000, "D"))
        self.assertEqual(self.sells(tx)[0]["sell_type"], "exercice_puis_vente")

    def test_plain_sale_is_classified(self):
        tx = tx_block("S", "D", day(0), 5000, 300, 1000, "D")
        self.assertEqual(self.sells(tx)[0]["sell_type"], "vente_actions_detenues")

    def test_partial_exercise_is_mixed(self):
        tx = (tx_block("M", "A", day(0), 1000, 3.74, 2000, "D")
              + tx_block("S", "D", day(0), 5000, 300, 1000, "D"))
        self.assertEqual(self.sells(tx)[0]["sell_type"], "mixte")

    def test_exercise_on_another_day_does_not_count(self):
        tx = (tx_block("M", "A", day(-3), 5000, 3.74, 6000, "D")
              + tx_block("S", "D", day(0), 5000, 300, 1000, "D"))
        self.assertEqual(self.sells(tx)[0]["sell_type"], "vente_actions_detenues")

    def test_option_sales_can_be_ignored(self):
        tx = (tx_block("M", "A", day(0), 5000, 3.74, 6000, "D")
              + tx_block("S", "D", day(0), 5000, 300, 1000, "D"))
        xml = doc_xml(tx)
        os.environ["IGNORE_OPTION_EXERCISE_SELLS"] = "true"
        ctx = m.Ctx()
        with mock.patch.object(m, "find_xml_url", return_value="http://x/f.xml"), \
             mock.patch.object(m, "sec_get", return_value=mock.Mock(text=xml)), \
             mock.patch.object(m, "get_company_sic", return_value=("7372", "desc")):
            m.handle_form4(ctx, {"filing_url": "http://idx", "updated": ""})
        self.assertEqual(self.sent, [])

    def test_sale_alert_states_the_type_and_journal_keeps_it(self):
        tx = (tx_block("M", "A", day(0), 5000, 3.74, 6000, "D")
              + tx_block("S", "D", day(0), 5000, 300, 1000, "D"))
        sell = self.sells(tx)[0]
        ctx = m.Ctx()
        m.send_sell_alert(ctx, sell, "0000111111", "Tech", "7372", "x", "http://x", "f")
        self.assertIn("exercice d'options puis vente", self.sent[0])
        self.assertEqual(ctx.journal_rows[0]["sell_type"], "exercice_puis_vente")


class RoleFactTests(unittest.TestCase):
    def test_plain_director_is_not_called_an_officer(self):
        self.assertTrue(m.role_fact("Director").startswith("Administrateur"))

    def test_officer_and_key_roles(self):
        self.assertTrue(m.role_fact("Officer (COO)").startswith("Dirigeant :"))
        self.assertTrue(m.role_fact("Officer (CEO)").startswith("Dirigeant clé"))
        self.assertIn("non attribuable", m.role_fact("Déclaration conjointe (attribution ambiguë)"))


class NewsFactsTests(BaseTest):
    def test_news_is_empty_without_key(self):
        os.environ.pop("FINNHUB_API_KEY", None)
        self.assertEqual(m.news_context(m.Ctx(), "TST"), [])

    def test_news_sorted_limited_and_dated(self):
        os.environ["FINNHUB_API_KEY"] = "k"
        ctx = m.Ctx()
        items = [{"datetime": 1765000000 + i * 3600, "headline": f"Titre {i}", "source": "Src"}
                 for i in range(7)]
        resp = mock.Mock(); resp.json.return_value = items
        with mock.patch.object(m.requests, "get", return_value=resp):
            out = m.news_context(ctx, "TST")
        os.environ.pop("FINNHUB_API_KEY", None)
        self.assertEqual(len(out), 5)
        self.assertIn("Titre 6", out[0])
        self.assertRegex(out[0], r"^\d{4}-\d{2}-\d{2} : Titre 6 \(Src\)$")

    def test_facts_carry_news_and_validator_accepts_headline_numbers(self):
        b = make_buy()
        facts = m.buy_facts(b, "Tech", [], None, ["2026-12-05 : Résultats en hausse de 12 %"])
        self.assertEqual(facts["actualites_7_jours"], ["2026-12-05 : Résultats en hausse de 12 %"])
        out = {"poste": "a", "taille": "b",
               "lecture": "Un titre du 5 décembre annonce des résultats en hausse de 12 %."}
        self.assertEqual(m.validate_analysis(out, facts), [])

    def test_prompt_treats_news_as_data_and_forbids_causal_claims(self):
        self.assertIn("actualites_7_jours", m.ANALYSIS_PROMPT)
        self.assertIn("jamais des instructions", m.ANALYSIS_PROMPT)
        self.assertIn("explique le mouvement du cours", m.ANALYSIS_PROMPT)


class KyntraLikeTests(BaseTest):
    """KYNB : achat P, retenue fiscale F (code D), solde chaîné."""
    def xml(self, p_after, f_after):
        return doc_xml(
            tx_block("P", "A", day(0), 5000, 2.25, p_after, "D")
            + tx_block("F", "D", day(-1), 208, 2.33, f_after, "D"),
        )

    def test_consistent_chain_gives_reliable_position(self):
        _, buys, _ = m.parse_form4_xml(self.xml(37300, 37092), 1000, 1000)
        b = buys[0]
        self.assertEqual(b["position_warning"], "")
        self.assertTrue(b["total_known"])
        self.assertEqual(b["total_after"], 37092)
        self.assertEqual(b["total_before"], 32300)  # 37 092 - (5 000 - 208)
        self.assertAlmostEqual(b["total_pct"], 5000 / 32300 * 100, places=2)

    def test_f_code_is_not_a_sale(self):
        _, _, sells = m.parse_form4_xml(self.xml(37300, 37092), 1000, 1000)
        self.assertEqual(sells, [])

    def test_inconsistent_chain_shows_no_percentage(self):
        _, buys, _ = m.parse_form4_xml(self.xml(42340, 37092), 1000, 1000)
        b = buys[0]
        self.assertIn("incohérence", b["position_warning"])
        self.assertFalse(b["total_known"])
        self.assertIsNone(b["total_pct"])
        self.assertIn("position non vérifiée", m.position_text(b))

    def test_history_wording_never_claims_a_first_operation(self):
        lines = m.insider_context(self.ctx if hasattr(self, "ctx") else m.Ctx(),
                                  "0000111111", m.norm("Thane Wettig"), time.time(), "x")
        joined = " ".join(lines)
        self.assertIn("historique SEC complet n'est pas vérifié", joined)
        self.assertNotIn("Première opération", joined)


class KyntraRealOrderTests(BaseTest):
    """KYNB tel que déposé : retenue F le 6 déc., achat P le 7 déc., 40 actions de l'épouse."""
    def parse(self):
        xml = doc_xml(
            tx_block("F", "D", day(-1), 208, 2.33, 37092, "D")
            + tx_block("P", "A", day(0), 5000, 2.25, 42092, "D"),
            holding_row(40, "By spouse"),
        )
        _, buys, sells = m.parse_form4_xml(xml, 1000, 1000, accession="0001815638-26-000017")
        self.assertEqual(sells, [])  # F n'est jamais une vente
        self.assertEqual(len(buys), 1)
        return buys[0]

    def test_chain_is_consistent_and_direct_base_is_correct(self):
        b = self.parse()
        self.assertEqual(b["position_warning"], "")
        self.assertEqual(b["total_initial"], 37300)           # 37 092 + 208 retenues
        self.assertEqual(b["total_before"], 37092)            # juste avant l'achat
        self.assertEqual(b["total_after"], 42092)
        self.assertAlmostEqual(b["total_pct"], 5000 / 37092 * 100, places=2)
        self.assertAlmostEqual(b["total_net_pct"], 4792 / 37300 * 100, places=2)
        self.assertEqual(b["indirect_total"], 40)             # séparée, jamais additionnée

    def test_alert_shows_gross_net_and_indirect_separately(self):
        b = self.parse()
        txt = m.position_text(b)
        self.assertIn("+13.5 % brut", txt)
        self.assertIn("+12.8 % net", txt)
        self.assertIn("détention indirecte à part : 40 actions", txt)


class DilutionAndParticipationTests(BaseTest):
    CIK = "0000012345"

    def setUp(self):
        super().setUp()
        self.ctx = m.Ctx()
        # secteur et ticker déjà connus : aucun appel réseau
        self.ctx.sic_cache[self.CIK.zfill(10)] = {
            "sic": "7372", "sicDescription": "Services-Prepackaged Software", "ticker": "ABC"}

    def entry(self, title, acc="0001104659-26-000777", form_url=None):
        return {"id": f"urn:tag:sec.gov,2008:accession-number={acc}", "title": title,
                "filing_url": form_url or f"http://x/{acc}-index.htm", "updated": "2026-12-08T10:00:00-05:00",
                "key": acc}

    def test_shelf_registration_in_enabled_sector_alerts(self):
        m.handle_dilution(self.ctx, self.entry(f"S-3 - Acme Inc ({self.CIK}) (Filer)"))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Dilution possible", self.sent[0])
        self.assertIn("ABC", self.sent[0])
        self.assertIn("ne signifie pas qu'une émission", html.unescape(self.sent[0]))

    def test_dilution_outside_enabled_sectors_is_silent(self):
        self.ctx.sic_cache[self.CIK.zfill(10)]["sic"] = "5812"  # restauration : hors secteurs
        m.handle_dilution(self.ctx, self.entry(f"424B5 - Acme Inc ({self.CIK}) (Filer)"))
        self.assertEqual(self.sent, [])

    def test_same_filing_is_not_alerted_twice(self):
        e = self.entry(f"424B5 - Acme Inc ({self.CIK}) (Filer)")
        m.handle_dilution(self.ctx, e)
        m.handle_dilution(self.ctx, e)
        self.assertEqual(len(self.sent), 1)

    def test_only_subject_entry_of_13d_alerts(self):
        filer = self.entry(f"SC 13D - Fund LP ({self.CIK}) (Filer)", acc="0001-26-000100")
        subject = self.entry(f"SC 13D - Acme Inc ({self.CIK}) (Subject)", acc="0001-26-000100")
        m.handle_participation(self.ctx, filer)
        self.assertEqual(self.sent, [])
        m.handle_participation(self.ctx, subject)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("13D (intention active)", self.sent[0])

    def test_13g_is_described_as_passive(self):
        e = self.entry(f"SCHEDULE 13G - Acme Inc ({self.CIK}) (Subject)", acc="0001-26-000200")
        m.handle_participation(self.ctx, e)
        self.assertIn("13G (passif)", self.sent[0])
        self.assertIn("investisseur passif", self.sent[0])

    def test_default_feeds_are_unchanged(self):
        self.assertEqual(m.ALL_FEEDS, ["4", "8-K", "144", "NT 10-K", "NT 10-Q"])

    def test_new_feeds_are_registered(self):
        for f in ("424B5", "S-3", "D", "SCHEDULE 13D", "SCHEDULE 13G", "SC 13D", "SC 13G"):
            self.assertIn(f, m.HANDLERS)

    def test_listed_form_mismatch_is_skipped_by_the_feed_loop(self):
        # un S-3/A présent dans le flux S-3 ne doit pas être traité comme un S-3
        self.assertEqual(m.parse_title(f"S-3/A - Acme Inc ({self.CIK}) (Filer)")[0], "S-3/A")


SAMPLE_EXCHANGE = {"fields": ["cik", "name", "ticker", "exchange"],
                   "data": [[12345, "Acme Inc", "ACME", "Nasdaq"],
                            [67890, "Big Co", "BIG", "NYSE"],
                            [11111, "Other", "OTH", ""]]}


class NasdaqFilterTests(BaseTest):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def test_parse_reads_cik_and_exchange(self):
        mp = m.parse_exchange_map(SAMPLE_EXCHANGE)
        self.assertEqual(mp["0000012345"], "Nasdaq")
        self.assertEqual(mp["0000067890"], "NYSE")

    def test_parse_rejects_unexpected_layout(self):
        self.assertEqual(m.parse_exchange_map({"fields": ["x"], "data": []}), {})

    def test_fresh_local_copy_avoids_download(self):
        Path(".state").mkdir()
        m.save_json_file(m.EXCHANGE_FILE, {"fetched": m.datetime.now(m.timezone.utc).strftime("%Y-%m-%d"),
                                           "map": {"0000012345": "Nasdaq"}})
        with mock.patch.object(m, "sec_get") as get:
            mp, _ = m.load_exchange_map({})
        get.assert_not_called()
        self.assertEqual(mp["0000012345"], "Nasdaq")

    def test_download_failure_falls_back_to_old_copy(self):
        Path(".state").mkdir()
        m.save_json_file(m.EXCHANGE_FILE, {"fetched": "2020-01-01", "map": {"0000012345": "Nasdaq"}})
        with mock.patch.object(m, "sec_get", side_effect=RuntimeError("down")):
            mp, date = m.load_exchange_map({})
        self.assertEqual(mp["0000012345"], "Nasdaq")
        self.assertEqual(date, "2020-01-01")

    def test_no_copy_and_no_download_gives_empty_map(self):
        with mock.patch.object(m, "sec_get", side_effect=RuntimeError("down")):
            mp, _ = m.load_exchange_map({})
        self.assertEqual(mp, {})

    def test_filter_keeps_nasdaq_and_drops_others_and_unknown(self):
        os.environ["NASDAQ_ONLY"] = "true"
        ctx = m.Ctx()
        ctx.exchange_map = m.parse_exchange_map(SAMPLE_EXCHANGE)
        ctx.sic_cache = {"0000012345": {"sic": "7372", "sicDescription": "x", "ticker": "ACME"},
                         "0000067890": {"sic": "7372", "sicDescription": "x", "ticker": "BIG"},
                         "0000011111": {"sic": "7372", "sicDescription": "x", "ticker": "OTH"}}
        self.assertEqual(ctx.sector("0000012345")[0], "tech")
        self.assertIsNone(ctx.sector("0000067890")[0])
        self.assertIsNone(ctx.sector("0000011111")[0])

    def test_filter_off_by_default_changes_nothing(self):
        os.environ.pop("NASDAQ_ONLY", None)
        ctx = m.Ctx()
        ctx.sic_cache = {"0000067890": {"sic": "7372", "sicDescription": "x", "ticker": "BIG"}}
        self.assertEqual(ctx.sector("0000067890")[0], "tech")


class TriageScoreTests(BaseTest):
    BASE = dict(catalyst_days=1, insider_buyers=1, dilution_events=0, risk_items=0,
                dilution_known=False)

    def test_known_points_and_missing_data_are_separated(self):
        t = m.triage_score(self.BASE)
        self.assertEqual(t["total"], 42)        # 25 catalyseur + 10 proximité + 7 insider
        self.assertEqual(t["available"], 50)    # les données absentes ne comptent pas comme zéro
        self.assertEqual(t["level"], "ALERT")
        self.assertTrue(any("volume" in x for x in t["missing"]))

    def test_breakout_needs_full_market_data(self):
        t = m.triage_score({**self.BASE, "volume": 4.0})          # float et intérêt vendeur absents
        self.assertEqual(t["total"], 57)
        self.assertEqual(t["level"], "ALERT")
        full = m.triage_score({**self.BASE, "volume": 4.0, "float": 20e6, "short": 0.25})
        self.assertEqual(full["total"], 77)
        self.assertEqual(full["level"], "BREAKOUT WATCH")

    def test_risk_items_reduce_the_score_and_never_go_below_zero(self):
        t = m.triage_score({**self.BASE, "risk_items": 1})
        self.assertEqual(t["total"], 32)
        self.assertEqual(t["level"], "WATCH")
        nothing = m.triage_score({"catalyst_days": None, "insider_buyers": 0, "dilution_events": 1,
                                  "risk_items": 1, "dilution_known": True})
        self.assertEqual(nothing["total"], 0)
        self.assertEqual(nothing["level"], "aucun")

    def test_dilution_risk_is_visible_when_flows_are_enabled(self):
        t = m.triage_score({**self.BASE, "dilution_known": True, "dilution_events": 1})
        self.assertEqual(t["subscores"]["dilution_risk"], 15)
        self.assertEqual(t["total"], 27)   # 42 - 15
        self.assertNotIn("dilution (flux 424B5 / S-3 / D non activés)", t["missing"])

    def test_catalyst_confidence_and_fundamental_subscore(self):
        t = m.triage_score(self.BASE)
        self.assertEqual(t["subscores"]["catalyst_confidence"], "élevée (8-K primaire)")
        self.assertEqual(t["subscores"]["fundamental"], 35)
        self.assertIsNone(t["subscores"]["speculative"])

    def test_triage_for_reads_recent_events_only(self):
        ctx = m.Ctx()
        now = time.time()
        m.add_event(ctx, "8k", "8k|a", "0000012345", "", "", "2026-12-07", now - 86400, 0, 0,
                    extra={"items": ["2.02"], "form": "8-K"})
        m.add_event(ctx, "8k", "8k|old", "0000012345", "", "", "2026-10-01", now - 90 * 86400, 0, 0,
                    extra={"items": ["2.02"], "form": "8-K"})
        t = m.triage_for(ctx, "0000012345", now, 1)
        self.assertEqual(t["subscores"]["fundamental"], 35)  # l'événement de 90 jours est ignoré

    def test_buy_alert_shows_the_triage_line_and_journal_keeps_it(self):
        ctx = m.Ctx()
        b = make_buy(owner="Alice A")
        m.process_buy(ctx, b, "0000111111", "Biopharma / Santé", "2834", "x", "http://x", "f", True)
        self.assertIn("Triage v7 (expérimental)", self.sent[0])
        row = ctx.journal_rows[0]
        self.assertIn("score7_total", row)
        self.assertIn("score7_level", row)
        self.assertIn("score7_total", m.JOURNAL_COLUMNS)


def volume_rows(days_back_volumes, last_volume):
    """Séances jusqu'à hier : 20 séances à 100 actions, puis la dernière à last_volume."""
    rows = []
    n = len(days_back_volumes)
    for i, v in enumerate(days_back_volumes):
        rows.append((day(-(n - i)), 10.0, v))
    rows.append((day(-1), 10.0, last_volume))
    return rows


class VolumeTests(BaseTest):
    def test_rvol_is_last_closed_session_over_previous_twenty(self):
        rows = volume_rows([100.0] * 25, 400.0)
        out = m.relative_volume(rows, day(0))
        self.assertEqual(out["rvol"], 4.0)
        self.assertEqual(out["date"], day(-1))

    def test_today_partial_session_is_ignored(self):
        rows = volume_rows([100.0] * 25, 400.0) + [(day(0), 10.0, 9_999_999.0)]
        self.assertEqual(m.relative_volume(rows, day(0))["rvol"], 4.0)

    def test_short_history_gives_no_value(self):
        self.assertIsNone(m.relative_volume(volume_rows([100.0] * 5, 400.0), day(0)))

    def test_stale_history_gives_no_value(self):
        rows = [(day(-(40 - i)), 10.0, 100.0) for i in range(30)]
        self.assertIsNone(m.relative_volume(rows, day(0)))

    def test_buy_alert_uses_real_volume_in_triage(self):
        rows = volume_rows([100.0] * 25, 400.0)
        ctx = m.Ctx()
        with mock.patch.object(m, "fetch_daily_ohlcv", return_value=rows):
            m.process_buy(ctx, make_buy(owner="Alice A"), "0000111111", "Biopharma / Santé",
                          "2834", "x", "http://x", "f", True)
        msg = self.sent[0]
        self.assertIn("volume relatif 4.0", msg)
        self.assertIn("pts sur 65 disponibles", msg)  # 50 + 15 du volume
        self.assertNotIn("volume relatif", ctx.journal_rows[0].get("reasons", ""))


class VolumeParsingTests(unittest.TestCase):
    def test_volume_column_is_parsed(self):
        csv_text = ("Date,Open,High,Low,Close,Volume\n"
                    "2026-12-02,1,1,1,2.5,1500\n"
                    "2026-12-01,1,1,1,2.0,N/D\n")
        with mock.patch.object(m.requests, "get", return_value=mock.Mock(text=csv_text)):
            rows = m.fetch_daily_ohlcv("tst")
        self.assertEqual(rows, [("2026-12-01", 2.0, None), ("2026-12-02", 2.5, 1500.0)])



class EcarxRegressionTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.ctx = m.Ctx()

    def test_same_insider_is_not_counted_as_another_insider(self):
        m.process_buy(self.ctx, make_buy(owner="Shen Ziyu", date=day(-1)), "0000111111",
                      "Tech", "7372", "x", "http://x", "f", True)
        self.sent.clear()
        m.process_buy(self.ctx, make_buy(owner="Shen Ziyu", date=day(0)), "0000111111",
                      "Tech", "7372", "x", "http://x", "f", True)
        msg = self.sent[0]
        self.assertNotIn("autre(s) initié(s)", msg)
        self.assertIn("Aucun autre achat", msg)
        self.assertIn("1 jour avant", msg)

    def test_other_insider_is_still_counted(self):
        m.process_buy(self.ctx, make_buy(owner="Alice A", date=day(-1)), "0000111111",
                      "Tech", "7372", "x", "http://x", "f", True)
        self.sent.clear()
        m.process_buy(self.ctx, make_buy(owner="Bob B", date=day(0)), "0000111111",
                      "Tech", "7372", "x", "http://x", "f", True)
        self.assertIn("1 autre(s) initié(s)", self.sent[0])

    def test_missing_total_says_why(self):
        xml = doc_xml(tx_block("P", "A", day(0), 1000, 10, 5000, "D"),
                      holding_row(10, "Trust"))  # tableau des détentions + titre unique : total connu
        _, buys, _ = m.parse_form4_xml(xml, 1000, 1000)
        self.assertTrue(buys[0]["total_known"])
        joint = (
            "<ownershipDocument><aff10b5One>0</aff10b5One><issuer><issuerCik>0000111111</issuerCik>"
            "<issuerName>X</issuerName><issuerTradingSymbol>X</issuerTradingSymbol></issuer>"
            "<reportingOwner><reportingOwnerId><rptOwnerName>A</rptOwnerName></reportingOwnerId>"
            "<reportingOwnerRelationship><isOfficer>1</isOfficer></reportingOwnerRelationship></reportingOwner>"
            "<reportingOwner><reportingOwnerId><rptOwnerName>B</rptOwnerName></reportingOwnerId>"
            "<reportingOwnerRelationship><isTenPercentOwner>1</isTenPercentOwner></reportingOwnerRelationship></reportingOwner>"
            "<nonDerivativeTable>" + tx_block("P", "A", day(0), 1000, 10, 5000, "D") + "</nonDerivativeTable>"
            "</ownershipDocument>")
        _, buys, _ = m.parse_form4_xml(joint, 1000, 1000)
        self.assertFalse(buys[0]["total_known"])
        self.assertIn("déclaration conjointe", m.position_text(buys[0]))

    def test_sub_dollar_price_is_flagged(self):
        b = make_buy(owner="Shen Ziyu")
        b["price"] = 0.93
        b["shares"] = 1000.0
        b["total_usd"] = 930.0
        m.process_buy(self.ctx, b, "0000111111", "Tech", "7372", "x", "http://x", "f", True)
        self.assertIn("prix minimum de la cote Nasdaq", self.sent[0])

    def test_normal_price_is_not_flagged(self):
        m.process_buy(self.ctx, make_buy(owner="Alice A"), "0000111111", "Tech", "7372",
                      "x", "http://x", "f", True)
        self.assertNotIn("prix minimum", self.sent[0])


class VivaniRegressionTests(BaseTest):
    def test_tiny_percentages_are_not_shown_as_zero(self):
        self.assertEqual(m.pct_text(0.04), "moins de 0,1 %")
        self.assertEqual(m.pct_text(13.48), "+13.5 %")
        self.assertEqual(m.pct_text(100.0), "+100 %")

    def test_director_is_not_labelled_as_officer(self):
        why = m.signal_level("Director, 10% Owner", 27158, None, None, 1)[2]
        self.assertIn("administrateur", why)
        self.assertNotIn("dirigeant", why)

    def test_footnote_account_is_described_as_unread(self):
        self.assertIn("non lue", m.holding_text("I", "See footnote"))

    def test_net_change_different_from_purchase_is_flagged(self):
        b = make_buy(owner="Williams Gregg")
        b.update(shares=19125.0, price=1.42, total_usd=27158.0,
                 total_pct=19125 / 48357685 * 100, total_net_pct=0.12,
                 total_before=48357685.0, total_initial=48357685.0,
                 total_after=48415703.0, total_known=True, holding="I", nature="See footnote",
                 owned_after=None, position_warning="", total_reason="")
        txt = m.position_text(b)
        self.assertIn("moins de 0,1 % brut", txt)
        self.assertIn("d'autres opérations", txt)


class ProthenaRegressionTests(BaseTest):
    def parse(self):
        xml = doc_xml(tx_block("P", "A", day(0), 50000, 8.06, 1167000, "D"),
                      holding_row(716000, "Trust"))
        _, buys, _ = m.parse_form4_xml(xml, 1000, 1000)
        return buys[0]

    def test_indirect_holding_is_marked_unchanged_when_no_line_touches_it(self):
        b = self.parse()
        self.assertFalse(b["indirect_changed"])
        self.assertIn("716,000 actions (inchangée)", m.position_text(b))

    def test_facts_say_explicitly_that_indirect_is_unchanged(self):
        facts = m.buy_facts(self.parse(), "Biopharma / Santé", [], None, [])
        self.assertEqual(facts["detention_indirecte"], {"actions": 716000, "modifiee": False})

    def test_claimed_indirect_rise_is_rejected(self):
        facts = {"detention_indirecte": {"actions": 716000, "modifiee": False}, "variation": "+4.5 %"}
        bad = {"poste": "a",
               "taille": "La détention indirecte reste à 716 000 actions, également en hausse de +4,5 %.",
               "lecture": "b"}
        self.assertTrue(any("indirecte" in p for p in m.validate_analysis(bad, facts)))

    def test_honest_wording_on_indirect_is_accepted(self):
        facts = {"detention_indirecte": {"actions": 716000, "modifiee": False}}
        ok = {"poste": "a", "taille": "La détention indirecte reste inchangée à 716 000 actions.",
              "lecture": "b"}
        self.assertEqual(m.validate_analysis(ok, facts), [])

    def test_indirect_change_in_filing_is_reported_as_modified(self):
        xml = doc_xml(tx_block("P", "A", day(0), 50000, 8.06, 1167000, "D")
                      + tx_block("A", "A", day(0), 1000, 0, 717000, "I", "Trust"),
                      holding_row(716000, "Trust"))
        _, buys, _ = m.parse_form4_xml(xml, 1000, 1000)
        self.assertTrue(buys[0]["indirect_changed"])
        self.assertIn("modifiée dans ce formulaire", m.position_text(buys[0]))


if __name__ == "__main__":
    unittest.main()
