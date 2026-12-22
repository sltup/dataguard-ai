import unittest
from pathlib import Path

import duckdb


SQL = Path(__file__).resolve().parents[1] / "warehouse" / "controls"


class ProductControlsTest(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect()
        self.addCleanup(self.db.close)
        self.db.execute("""
            create table payment_orders(org varchar, doc varchar, kind varchar, issued date);
            create table presentations(org varchar, doc varchar, attempt varchar, submitted date);
            create table mpl_events(org varchar, segment varchar, event_id varchar, event_date date,
                volume decimal(18,2), pdn_pct decimal(8,3), collateral_pct decimal(8,3), over_5y boolean);
            create table mpl_groups(org varchar, segment varchar, scope varchar, quarter_start date,
                complete boolean, closed boolean, expected_volume decimal(18,2));
        """)

    def query(self, name):
        return self.db.execute((SQL / (name + ".sql")).read_text()).fetchall()

    def test_presentation_not_execution_and_tenant_keys(self):
        self.db.execute("""
            insert into payment_orders values ('A','1','payment','2026-10-01'),
                ('B','1','collection','2026-10-02'),('A','2','demand','2026-10-02');
            insert into presentations values ('A','1','a','2026-10-11'),('A','1','b','2026-10-12'),
                ('B','1','c','2026-10-12'),('A','2','d','2026-10-01'),('A','3','e',null);
        """)
        self.assertCountEqual(self.query("payment_days"), [
            ("A","1","a",10,"within"), ("A","1","b",11,"review"), ("B","1","c",10,"within"),
            ("A","2","d",-1,"data_quality"), ("A","3","e",None,"data_quality")])

    def test_duplicates_and_other_documents_cannot_pass(self):
        self.db.execute("""
            insert into payment_orders values ('A','1','payment','2026-10-01'),
                ('A','1','payment','2026-10-01'), ('A','2','other','2026-10-01'),
                ('A','3','payment','2026-10-01');
            insert into presentations values ('A','1','a','2026-10-12'),('A','2','b','2026-10-12'),
                ('A','3','c','2026-10-11'),('A','3','c','2026-10-11');
        """)
        self.assertEqual(dict((r[2],r[4]) for r in self.query("payment_days")),
                         {"a":"data_quality","b":"unknown_scope","c":"data_quality"})

    def add_group(self, segment, scope="universal", closed=True):
        self.db.execute("insert into mpl_groups values ('A',?,?,'2026-10-01',true,?,100)", [segment,scope,closed])

    def event(self, segment, key, amount, pdn, ratio=None, long=False):
        self.db.execute("insert into mpl_events values ('A',?,?,'2026-10-01',?,?,?,?)",
                        [segment,key,amount,pdn,ratio,long])

    def results(self):
        self.db.execute("create view mpl_buckets as " + (SQL / "mpl_events.sql").read_text())
        rows = self.query("mpl_limits")
        self.assertEqual(len(rows), len({r[:3] for r in rows}))
        return {(segment,rule):(part,total,cap,status) for org,segment,rule,part,total,cap,status in rows}

    def test_volume_not_count_and_period_boundaries(self):
        self.add_group("cash")
        self.event("cash","a",1,81)
        self.event("cash","b",14,80)
        self.event("cash","c",85,50)
        self.db.execute("""
            update mpl_events set event_date='2026-12-31' where event_id='c';
            insert into mpl_events values ('A','cash','extra','2027-01-01',200,90,null,true),
              ('B','cash','a','2026-10-01',200,90,null,true)
        """)
        self.assertEqual(self.results(), {
            ("cash","first"):(15,100,15,"within"), ("cash","second"):(1,100,1,"within"),
            ("cash","term"):(0,100,1,"within")})

    def test_mortgage_union_counts_once_and_intersection_is_separate(self):
        for segment,ratio,safe in [("ddu",20,21),("housing",81,80)]:
            self.add_group(segment)
            self.event(segment,"a"+segment,2,81,ratio)
            self.event(segment,"b"+segment,4,50,ratio)
            self.event(segment,"c"+segment,94,80,safe)
        out = self.results()
        self.assertEqual(out[("ddu","first")],(6,100,5,"above_limit"))
        self.assertEqual(out[("ddu","second")],(2,100,1,"above_limit"))
        self.assertEqual(out[("housing","first")],(6,100,15,"within"))
        self.assertEqual(out[("housing","second")],(2,100,5,"within"))

    def test_open_period_and_scope(self):
        for segment,scope in [("card","universal"),("cash","mfo"),("housing","mfo"),("car","basic")]:
            self.add_group(segment,scope,False)
            self.event(segment,segment,100,90,90,True)
        out = self.results()
        self.assertEqual(out[("card","term")],(100,100,0,"provisional_above"))
        self.assertEqual(out[("cash","second")][-1],"provisional_above")
        self.assertNotIn(("cash","term"),out)
        self.assertEqual(out[("housing","scope")][-1],"unknown_scope")
        self.assertEqual(out[("car","scope")][-1],"unknown_scope")

    def test_incomplete_or_duplicate_data_never_produces_a_pass(self):
        for seg in ("car","other_car","ddu","house","other_mortgage","cash","card"):
            self.add_group(seg)
        self.event("car","a",50,20)
        self.event("car","a",50,20)
        self.event("other_car","b",99,10)
        self.event("ddu","c",100,80)
        self.event("house","d",100,None)
        self.event("cash","e",100,25,long=None)
        self.event("card","f",100,10)
        self.db.execute("update mpl_groups set complete=false where segment='card'")
        rows = self.results()
        self.assertEqual(len(rows),16)
        self.assertTrue(all(row[-1]=="data_quality" for row in rows.values()))

    def test_quarterly_input_without_individual_rows(self):
        self.db.execute("""
            create table mpl_buckets as select 'A' org,'car' segment,'mfo' as scope,
                date '2026-10-01' quarter_start,true complete,true closed,100 total,20 part1,2 part2,null long_part
        """)
        self.assertCountEqual(self.query("mpl_limits"),[
            ("A","car","first",20,100,20,"within"), ("A","car","second",2,100,1,"above_limit")])
        for assignment in ("part1=1","part1=101","total=0","part1=null","closed=null"):
            self.db.execute("begin")
            self.db.execute("update mpl_buckets set " + assignment)
            self.assertEqual({r[-1] for r in self.query("mpl_limits")},{"data_quality"})
            self.db.execute("rollback")
        self.db.execute("update mpl_buckets set quarter_start='2027-01-01'")
        self.assertEqual([r[-1] for r in self.query("mpl_limits")],["unknown_scope"])

    def test_unmapped_segment_cannot_silently_disappear(self):
        self.add_group("car")
        self.event("car","a",100,20)
        self.event(None,"b",30,90)
        self.assertEqual({row[-1] for row in self.results().values()}, {"data_quality"})

    def test_duplicate_group_and_open_quarter(self):
        self.add_group("car",closed=False)
        self.add_group("house")
        self.add_group("house")
        self.event("house","a",100,20)
        self.event("car","b",100,20)
        self.db.execute("create view mpl_buckets as " + (SQL / "mpl_events.sql").read_text())
        rows = self.query("mpl_limits")
        self.assertEqual({r[-1] for r in rows if r[1]=="house"},{"data_quality"})
        self.assertEqual({r[-1] for r in rows if r[1]=="car"},{"provisional_within"})

    def test_wide_table_and_normalized_orders_agree(self):
        self.db.execute("""
            create table wide as select 'A' org,'1' doc,'payment' kind, date '2026-10-01' issued,
                'a' attempt, date '2026-10-12' submitted, date '2026-10-13' executed;
            insert into payment_orders select org,doc,kind,issued from wide;
            insert into presentations select org,doc,attempt,submitted from wide;
        """)
        self.assertEqual(self.query("payment_days"), [("A","1","a",11,"review")])
