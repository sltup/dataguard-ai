"""The index describes math without executing pasted source material or assuming legal applicability."""
import json
from pathlib import Path
import tempfile
import unittest


class Expressions(unittest.TestCase):
    def test_logical_zones_keep_strict_boundaries_and_conditions_together(self):
        from dataguard.basel_math import expression
        x=expression("Red = any_of(rho<0.7,KS>0.12)")
        y=expression("Green = all_of(rho>0.80,KS<0.09)")
        self.assertEqual(x["inputs"],["KS","rho"])
        self.assertEqual(x["outputs"],["Red"])
        self.assertIn(r"\lor",x["tex"])
        self.assertIn(r"\land",y["tex"])
        self.assertIn("25",expression("S = round_to(S_raw,25)")["tex"])
        for bad in ["all_of(x)","any_of(a,b,c,d,e,f,g,h,i)","round_to(a)"]:
            with self.assertRaises(ValueError):
                expression(bad)

    def test_numeric_display_precision_includes_percentages_and_single_equalities(self):
        from dataguard.basel_math import expression, arithmetic
        for formula,status in [("1.25*pct(0.9) = pct(1.125)","exact"),
                               ("pct(50)^2 = pct(25)","exact"),
                               ("100-0.5*100 = 50","exact"),
                               ("1/3 = pct(33.3)","rounded"),("1/3 = pct(33.30)","review"),
                               ("-1/3 = -pct(33.30)","review"),("1/3 = 0.3","rounded")]:
            with self.subTest(formula=formula):
                self.assertEqual(arithmetic(expression(formula))["status"],status)
        self.assertIsNone(arithmetic(expression("1/3 = 0.3+0")))
        self.assertIsNone(arithmetic(expression("x = 0.3")))
        self.assertIsNone(arithmetic(expression("3 = 3")))
        self.assertIsNone(arithmetic(expression("abs(A) = 35")))

    def test_all_graphics_keep_original_origin_even_when_shapes_match(self):
        from dataguard.basel_math import graphics, checked_graphics, GRAPHICS
        from collections import Counter
        records=graphics()
        self.assertEqual(len(records),495)
        self.assertEqual(len({x["id"] for x in records}),495)
        self.assertEqual(len({x["reference"] for x in records}),225)
        self.assertEqual(sum(len(x["expressions"]) for x in records),503)
        self.assertTrue(all(not x["automatic"] and x["kind"]!="review" and
                            x["ru"] and x["en"] for x in records))
        self.assertEqual(Counter(x["kind"] for x in records),
            dict(formula=205,symbol=202,illustration=55,diagram=4,condition=9,definition=3,fragment=17))
        self.assertEqual(Counter(t["arithmetic"]["status"] for x in records
                          for t in x["expressions"] if "arithmetic" in t),
                         {"exact":19,"rounded":12,"review":3})
        left,right=[r for r in records if r["reference"]=="MAR50.65"]
        self.assertEqual(left["image_sha256"],right["image_sha256"])
        self.assertNotEqual(left["ru"],right["ru"])
        with self.assertRaises(ValueError):
            checked_graphics(GRAPHICS.read_bytes().replace(b"0.999",b"0.998"))

    def test_reconstructions_do_not_overwrite_printed_examples_or_create_limits(self):
        from dataguard.basel_math import graphics,arithmetic
        by_ref={t["reference"]:t for t in graphics() if "reconstruction" in t}
        self.assertEqual(set(by_ref),{"CRE99.40","CRE99.76","CRE99.79"})
        for ref,printed,calc,early in [("CRE99.40","569","569.8","569.471"),
                                       ("CRE99.76","5406","5405.4","5405.61598"),
                                       ("CRE99.79","936","936.6","936.45")]:
            with self.subTest(ref=ref):
                record=by_ref[ref]
                check=record["expressions"][0]["arithmetic"]
                self.assertEqual((check["status"],check["printed"],check["calculated"]),("review",printed,calc))
                alt=record["reconstruction"]
                self.assertEqual(alt["tree"][0],"approx")
                self.assertIn(r"\approx",alt["tex"])
                self.assertNotEqual(record["expressions"][0]["tree"][0],"approx")
                self.assertEqual(alt["arithmetic"]["status"],"rounded")
                self.assertEqual(arithmetic(alt),alt["arithmetic"])
                self.assertTrue(alt["arithmetic"]["calculated"].startswith(early))
                self.assertEqual(alt["arithmetic"]["printed"],printed)
                self.assertTrue(alt["references"])
                self.assertFalse(record["automatic"])

    def test_six_scenarios_positive_losses_and_two_shock_directions(self):
        from dataguard.basel_math import expression
        x=expression("EVE = max_for(i,1,6,max(0,sum_if(c,dEVE[i,c]>0,dEVE[i,c])))")
        self.assertEqual(x["inputs"],["dEVE"])
        self.assertIn(r"\max_{i=1}^{6}",x["tex"])
        self.assertIn(r"\pm ",expression("shock = pm(A*exp(-t/4))")["tex"])
        for bad in ["pm(a,b)","max_for(1,1,6,v)","max_for(i,1,K)"]:
            with self.assertRaises(ValueError):
                expression(bad)

    def test_mathematical_notation_for_desk_membership_basis_and_derivative(self):
        from dataguard.basel_math import expression
        self.assertIn(r"\in ",expression("i in GA")["tex"])
        self.assertIn(r"\partial",expression("diff(V[i],sigma[i])")["tex"])
        self.assertIn(r"\mathrm{cs}",expression("V(i,r[t],cs[t])")["tex"])
        self.assertEqual(expression("V(i,r[t],cs[t])")["inputs"],["cs","i","r","t"])
        with self.assertRaises(ValueError):
            expression("V(x)")

    def test_statement_examples_report_numeric_drift_and_do_not_create_new_limits(self):
        from dataguard.basel_math import expression, arithmetic
        x=expression("EAD = alpha*(RC+multiplier*AddOn) = 1.4*(60+1*347) = 569")
        self.assertEqual(x["outputs"],["EAD"])
        self.assertEqual(set(x["inputs"]),{"alpha","RC","multiplier","AddOn"})
        self.assertEqual(arithmetic(x),dict(status="review",calculated="569.8",printed="569",difference="0.8"))
        for formula,status in [("A = 296.35+50.415 = 347","rounded"),("A = 296.35+50.415 = 346.765","exact"),
                               ("A = abs(-2.01) = 2.01","exact"),("A = sqrt(2253+77344) = 282","rounded"),
                               ("A = max(0,10-8) = 2","exact"),("x = -Phi(0) = -0.5","exact")]:
            with self.subTest(formula=formula):
                self.assertEqual(arithmetic(expression(formula))["status"],status)
        for formula in ["A=1/0=9","A=2^999999=2","x=exp(9999)=0","x=V(i,x[k])=1","z=a+b", "x=3"]:
            with self.subTest(formula=formula):
                self.assertIsNone(arithmetic(expression(formula)))
        self.assertEqual(set(expression("K = sum_all(k,sum_if(l,l!=k,psi(V(i,x[k]),V(i,x[l]))))")["inputs"]),{"x","i"})
        self.assertIn(r"\psi", expression("psi(a,b)")["tex"])

    def test_normal_cdf_and_terms_in_a_recurrence_preserve_their_meaning(self):
        from dataguard.basel_math import expression
        self.assertIn(r"\Phi",expression("delta[i] = -Phi(-d[i])")["tex"])
        self.assertEqual(expression("LGD = sum_all(i,LGD[i]*EAD[i])/sum_all(i,EAD[i])")["inputs"],["EAD","LGD"])
        self.assertIn("V",expression("V[t] = max(V[t-1],E[t])")["inputs"])
        self.assertEqual(expression("V[t] = V[t-1]+1")["outputs"],["V"])
        self.assertIn(r"\overline",expression("mean(abs(X-Y))")["tex"])
        self.assertEqual(expression("sum_all(i,X[i]*sum_all(j,Y[i,j]))")["inputs"],["X","Y"])
        self.assertTrue(expression("mean(abs(X-Y))")["tex"].count(r"\left|"))

    def test_comparison_assignment_grouping_indices_summation_and_decimal_fidelity(self):
        from dataguard.basel_math import expression
        a=expression("K = LGD * N(G(PD)/sqrt(1-R)+sqrt(R/(1-R))*G(0.999)) - PD*LGD")
        self.assertEqual(a["outputs"],["K"])
        self.assertEqual(set(a["inputs"]),{"R","PD","LGD"})
        self.assertEqual(a["tree"][0],"=")
        self.assertIn("0.999",json.dumps(a["tree"]))
        self.assertIn("\\sqrt",a["tex"])
        b=expression("E[t] = sum_for(i,1,n,max(V[i,t]-C[i,t],0))")
        self.assertEqual(b["outputs"],["E"])
        self.assertEqual(set(b["inputs"]),{"V","C","n","t"})
        self.assertIn("\\sum",b["tex"])
        c=expression("0 <= EAD < 100.00")
        self.assertEqual(c["outputs"],[])
        self.assertIn("100.00",c["tex"])
        self.assertEqual(c["inputs"],["EAD"])
        self.assertEqual(expression("x = -2^2")["tree"][2],["neg",["^","2","2"]])
        self.assertIn("\\left(",expression("x = (a+b)*c")["tex"])
        self.assertIn("\\frac",expression("x = a/(b*c)")["tex"])
        self.assertEqual(expression("N(x)")["inputs"],["x"])

    def test_content_cannot_call_code_or_become_arbitrary_math_markup(self):
        from dataguard.basel_math import expression
        for bad in ["","exec(x)","a.b","s[::1]","(lambda x:x)(1)","__name__","a['user']",
                    "True","import math","x; y","sqrt(1,2)", "10%3", "2**4", "0xAA","2j","2e309",
                    "a # b", r"x\href", "x === y", "x = (a:=k)", "x = "+("a+"*500)+"a"]:
            with self.subTest(bad=bad[:40]),self.assertRaises(ValueError):
                expression(bad)

    def test_occurrences_preserve_context_even_for_repeated_symbols(self):
        from dataguard.basel_math import annotated
        inventory=dict(pdf="0"*64,assets=[
            dict(id="CRE31-001", reference="CRE31.5", page=265, image_sha256="b"*64),
            dict(id="CRE31-002", reference="CRE31.6", page=265, image_sha256="b"*64),
            dict(id="CRE31-003", reference="CRE31.7", page=265, image_sha256="c"*64)])
        text=("CRE31-001\tformula\tРасчёт\tCalculation\tX = A+B\n"
              "CRE31-002\tillustration\tПример\tExample\tX = A+B\n"
              "CRE31-003\tdiagram\tСхема\tDiagram\t-\n")
        rows=annotated(inventory,text)
        self.assertEqual([x["reference"] for x in rows],["CRE31.5","CRE31.6","CRE31.7"])
        self.assertEqual(rows[1]["kind"],"illustration")
        self.assertEqual(rows[2]["expressions"],[])
        self.assertTrue(all(not r["automatic"] for r in rows))
        for bad in [text.rsplit("\n",2)[0],text+text,text.replace("CRE31-002","CRE31-010"),
                    text.replace("X = A+B","<script>"),text.replace("diagram","formula"),
                    text.replace("formula","automated"),text.replace("\tCalculation\t","\t\t")]:
            with self.subTest(test=bad[:24]),self.assertRaises(ValueError):
                annotated(inventory,bad)
