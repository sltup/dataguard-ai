"""Audit the TE2025 relationships offline. Synthetic rows include broken snapshots."""
from decimal import Decimal
from importlib.util import find_spec
from pathlib import Path
import unittest


SQL = Path(__file__).resolve().parents[1] / "warehouse/controls/eba_2025.sql"
BANK = "TESTBANK" + "0" * 12
FIELDS = {
    "oth": "ASSETS_FV ASSETS_Stages Exposure Financial_instruments",
    "mrk": "Portfolio MKT_Modprod Mkt_risk",
    "cre": "Portfolio Country Country_rank Exposure Status Perf_Status NACE_codes",
    "sov": "Country Accounting_portfolio Maturity",
}


@unittest.skipUnless(find_spec("duckdb"), "install DuckDB")
class DisclosureTest(unittest.TestCase):
    def setUp(self):
        import duckdb

        self.db = duckdb.connect(":memory:", config={"threads": 2, "enable_external_access": False})
        self.addCleanup(self.db.close)
        for name, dimensions in FIELDS.items():
            columns = ("snapshot LEI_Code Period Sheet Item Amount " + dimensions).split()
            self.db.execute(f"create table eba_{name}_raw (" + ", ".join(c+" varchar" for c in columns) + ")")
        self.db.execute(SQL.read_text(encoding="utf-8"))

    def put(self, source, sheet, item, amount, *, bank=BANK, period="202506", snapshot="v1", **dims):
        self.assertLessEqual(set(dims), set(FIELDS[source].split()))
        fields = [snapshot, bank, period, sheet, item, amount]
        fields.extend(dims.get(d, "0") for d in FIELDS[source].split())
        self.db.execute(f"insert into eba_{source}_raw values (" + ",".join("?" * len(fields)) + ")", fields)

    def other(self, items, **scope):
        for item, amount in items.items():
            sheet = {1: "Capital", 2: "RWA OV1", 9: "Leverage"}[item // 100]
            self.put("oth", sheet, f"2520{item}", amount, **scope)

    def test_denominators_and_numerators_are_not_interchangeable(self):
        self.other({102: 12, 133: 15, 101: 16, 138: 100, 140: ".12", 141: ".15", 142: ".16",
                    154: 80, 155: ".12", 156: ".1875", 157: ".20", 901: 18, 903: 300, 905: ".06",
                    221: 80, 222: 20, 220: 100})
        self.other({102: 2}, Exposure="1")
        self.other({102: 3}, bank="x"*20)
        rows = self.db.execute("select item, quality, expected, delta from eba_ratios order by 1").fetchall()
        self.assertEqual(len(rows), 7)
        self.assertEqual([row[1] for row in rows], [None] * 7)
        self.assertEqual([row[2] for row in rows], [.12, .15, .16, .15, .1875, .2, .06])
        self.assertAlmostEqual(rows[3][3], -.03)
        self.assertEqual(self.db.execute("select expected,delta from eba_floor").fetchall(), [(100, 0)])

    def test_snapshot_date_and_bank_are_part_of_the_key(self):
        self.other({102: 10, 138: 100, 140: ".1"}, period="202412")
        self.other({102: 12, 138: 100, 140: ".12"}, snapshot="v2")
        self.other({102: 11, 138: 100, 140: ".1"})
        self.other({102: 13, 138: 0, 140: "0"}, bank="B"*20)
        self.assertEqual(self.db.execute("select count(*) from eba_ratios where period='202412'").fetchone()[0], 4)
        rows = self.db.execute("""select quality,expected from eba_ratios where item='2520140'
                                order by period,bank,snapshot""").fetchall()
        self.assertEqual(rows, [(None, .1), ("invalid_denominator", None), (None, .11), (None, .12)])

    def test_invalid_key_duplicate_and_missing_value_do_not_yield_a_number(self):
        for snapshot, scope in [("a", {}), ("b", {"period": "202513"}), ("c", {"bank": ""}),
                                ("d", {"bank": None}), ("", {})]:
            self.other({140: ".20", 102: 20, 138: 100}, snapshot=snapshot, **scope)
        self.other({102: 20}, snapshot="a")
        self.other({140: ".20", 102: "?", 138: 100}, snapshot="e")
        self.other({220: 100, 221: 100}, snapshot="f")
        found = self.db.execute("""select quality,expected from eba_ratios where item='2520140'
                                   and snapshot<>'f' order by snapshot""").fetchall()
        self.assertEqual(found, [(n, None) for n in ("invalid_key","duplicate","invalid_key","invalid_key",
                                                     "invalid_key","incomplete")])
        self.assertEqual(self.db.execute("select quality,delta from eba_floor where snapshot='f'").fetchall(),
                         [("incomplete", None)])

    def market(self, amounts, **scope):
        for i, amount in enumerate(amounts):
            self.put("mrk", "Market Risk", f"25204{i}1", amount, Portfolio="5", **scope)

    def test_independent_maxima_include_ctp_floor_and_already_adjusted_averages(self):
        # The higher leg changes from bucket to bucket. Summing all legs would count risk twice.
        self.market([500, 10, 7, 5, 14, 4, 8, 9, 6, 8])
        self.market([1]*10, Mkt_risk="1")
        self.put("mrk", "Market Risk", "2520401", "200", Portfolio="1")
        self.assertEqual(self.db.execute("select quality,expected,delta from eba_market").fetchall(),
                         [(None, Decimal("512.5"), Decimal("-12.5"))])

    def test_market_requires_all_branches_even_if_another_is_zero(self):
        self.market([0]*9)
        self.market([0]*10, snapshot="v2")
        self.market([0], snapshot="v2")
        self.market([0]*10, snapshot="v3")
        self.market([0]*8+[-1,0], snapshot="v4")
        self.assertEqual(self.db.execute("select quality,expected from eba_market order by snapshot").fetchall(),
                         [("incomplete",None), ("duplicate",None), (None,0), ("negative",None)])

    def test_default_and_stage3_overlap_is_not_an_additive_breakdown(self):
        for item, stage in [("2520603", 75), ("2520606", 110)]:
            for code, amount in [(0, 1000), (1, 900), (2, 100), (4, 80), (23, stage), (222, 2)]:
                self.put("cre", "NPE", item, amount, Status=2 if code==4 else 0, Perf_Status=code)
        self.put("cre", "NPE", "2520603", 700, Status=0, Perf_Status=4)
        self.assertEqual(self.db.execute("""select quality,delta,overlap_min,subset_review
            from eba_npe order by item""").fetchall(), [(None, 0, 55, False), (None, 0, None, True)])

    def test_missing_optional_subsets_do_not_hide_an_inconsistent_total(self):
        for code, amount in [(0, 100), (1, 70), (2, 29)]:
            self.put("cre", "NPE", "2520603", amount, Perf_Status=code)
        self.assertEqual(self.db.execute("""select quality,delta,overlap_min,subset_review
            from eba_npe""").fetchall(), [(None, 1, None, None)])

    def test_maturity_total_is_not_an_eighth_bucket_and_positions_can_be_short(self):
        for country in ("1","2","3"):
            for code, amount in enumerate([-3, 10, 0, 20, 1, 2, 3, 33], 1):
                if country=="2" and code==3:
                    continue
                self.put("sov", "Sovereign", "2520811", amount, Country=country, Maturity=code)
        self.put("sov", "Sovereign", "2520811", 0, Country=3, Maturity=5)
        self.put("sov", "Sovereign", "2520822", 150, Country=1, Maturity=8)
        self.assertEqual(self.db.execute("select quality,expected,delta from eba_maturity order by country").fetchall(),
                         [(None,33,0), ("incomplete",None,None), ("duplicate",None,None)])

    def test_totals_can_tie_even_when_pre_and_post_floor_values_are_swapped_between_forms(self):
        self.other({154: 90, 138: 80, 221: 80, 222: 10, 220: 90})
        self.other({154: 75, 138: 80}, snapshot="v2")
        self.other({154: 80, 138: 90, 221: 80, 222: 10, 220: 90}, snapshot="v3")
        self.other({154: 80}, snapshot="v3")
        rows = self.db.execute("""select quality,delta,before_delta,after_delta
                           from eba_floor order by snapshot""").fetchall()
        self.assertEqual(rows, [(None, 0, 10, -10), ("incomplete", None, None, None), (None, 0, None, 0)])

    def test_duplicate_optional_segment_suppresses_overlap_not_the_reconciliation(self):
        for code, amount in [(0, 125), (1, 25), (2, 100), (4, 80), (23, 75), (23, 75)]:
            self.put("cre", "NPE", "2520603", amount, Status=2 if code==4 else 0, Perf_Status=code)
        self.assertEqual(self.db.execute("""select quality,delta,overlap_min,subset_quality
            from eba_npe""").fetchall(), [(None, 0, None, "duplicate")])

    def test_one_subgroup_over_total_blocks_overlap_even_for_a_tiny_difference(self):
        for code, amount in [(0, 120), (1, 20), (2, 100), (4, 80), (23, "100.000005")]:
            self.put("cre", "NPE", "2520603", amount, Status=2 if code==4 else 0, Perf_Status=code)
        self.assertEqual(self.db.execute("""select quality,delta,overlap_min,subset_excess
            from eba_npe""").fetchall(), [(None, 0, None, Decimal("0.000005"))])

    def test_market_legs_are_available_for_explanation_only_on_complete_data(self):
        self.market([525, 10, 7, 5, 14, 4, 8, 9, 6, 8])
        self.market([510, 10, 7, 5, 14, 4, 8, 9], snapshot="v2")
        self.assertEqual(self.db.execute("""select var_capital,stressed,migration,correlation
            from eba_market order by snapshot""").fetchall(), [(10,14,8,9), (None,)*4])

    def test_change_in_reporting_scope_is_date_specific_and_does_not_infer_a_breach(self):
        self.other({210: 900, 211: 500, 212: 400, 213: 100, 219: 300}, period="202412")
        self.other({210: 990, 211: 500, 212: 430, 213: 100, 219: 210}, period="202503")
        self.other({210: 990, 211: 500, 212: 430, 219: 210}, period="202509")
        self.other({210: 990, 211: 500, 212: 430}, period="202506")
        rows = self.db.execute("""select quality,source_form,unallocated,combined
            from eba_market_scope order by period""").fetchall()
        self.assertEqual(rows, [(None, "C 02.00", 0, 1200), (None, "C 02.00.a", 60, 1200),
                                (None, "C 02.00.a", 60, None), ("invalid_key", None, None, None)])


@unittest.skipUnless(find_spec("duckdb"), "install DuckDB")
class PublishedExerciseTest(unittest.TestCase):
    def test_published_2025(self):
        """No downloads. A replacement of any CSV is a different snapshot."""
        import hashlib
        import duckdb

        root = SQL.parents[2] / "var/knowledge/bank-reports"
        hashes = {
            "oth": "1785417e172907b3a49623eb13e2cc6c7af26a02ae982bfe2ba3a70f782e4104",
            "cre": "a29ca3b808d4f51b6aa2d74ccb3cd39d05f416e10d26e16340cce45842637c99",
            "mrk": "61df1e82d48c0179437e688ac8c3dbdf37000de9b662db0911d8dd917fce84bc",
            "sov": "33e85cba051fac4d42c76272fb00b830cf26d9cab26398db32cc100135a0956c",
        }
        db = duckdb.connect(":memory:", config={"threads": 2, "memory_limit": "410MB",
                            "autoload_known_extensions": False, "autoinstall_known_extensions": False})
        self.addCleanup(db.close)
        for name, digest in hashes.items():
            path = root / f"eba-tr_{name}.csv"
            if not path.is_file():
                self.skipTest("Optional EBA release. See docs/EBA_BANK_MONITORING.md")
            self.assertFalse(path.is_symlink())
            with path.open("rb") as file:
                self.assertEqual(hashlib.file_digest(file,"sha256").hexdigest(), digest, path.name)
            db.read_csv(str(path), header=True, all_varchar=True, delimiter=",").create_view(f"source_{name}")
            db.execute(f"create temp view eba_{name}_raw as select '{digest}' as snapshot, * from source_{name}")
        db.execute(SQL.read_text(encoding="utf-8"))
        # Absolute residuals seen in this publication, not materiality limits.
        sizes = {"ratios": (2550, "0.000000000001"), "floor": (230, "0.00000001"),
                 "market": (463, "0.0005"), "npe": (844, "0.001"), "maturity": (54408, "0.00000000038")}
        for view, (results, bound) in sizes.items():
            with self.subTest(view=view):
                n, valid, maximum = db.execute(f"""select count(*), count(delta) filter(quality is null),
                            max(abs(delta)) from eba_{view}""").fetchone()
                self.assertEqual((n, valid), (results, results))
                self.assertLessEqual(Decimal(str(maximum)), Decimal(bound))
        self.assertEqual(db.execute("""select count(distinct bank),count(distinct (bank,period))
                           from eba_ratios""").fetchone(), (119,465))
        self.assertEqual(db.execute("""select countif(overlap_min>0), countif(subset_review)
                           from eba_npe where item='2520603'""").fetchone(), (381,16))
        self.assertEqual(db.execute("select countif(reported>0) from eba_market").fetchone()[0], 158)
        self.assertEqual(db.execute("""select period,count(*),countif(abs(unallocated)>.001)
            from eba_market_scope where quality is null and combined is not null group by period
            order by period""").fetchall(),
                         [("202409", 116, 0), ("202412", 119, 0), ("202503", 111, 12), ("202506", 119, 12)])
        self.assertEqual(db.execute("""select count(before_delta),count(after_delta),
                       max(abs(before_delta)),max(abs(after_delta)) from eba_floor""").fetchone(),
                         (230,230,Decimal(".001"),Decimal(".001")))
