"""Small public financial aggregates, transcribed from the cited columns.

An absent value remains absent. These are observations, never benchmarks,
legal thresholds, training labels or a claim about a filer's compliance.
"""

SOURCES={
    "mts_ifrs": ("Группа МТС · МСФО за 2025 год","2025-12-31","млн руб.",
                 "https://mts.ru/upload/contents/10677/MTS_IFRS_Cons_FS_24-25-rus.pdf",
                 "b29c1eae526d930a9b2c8ce8da6749bad296cf0cf1ed6744c88139918b1bc357"),
    "mts": ("МТС · РСБУ за 2025 год","2025-12-31","тыс. руб.",
            "https://mts.ru/upload/contents/10677/otchetnost_rsbu_2025.pdf",
            "be1047c713fe21e3935cb68be5098609d7389f26b4c044adb3ef373cf9860677"),
    "budget": ("СГСПУ · форма 0503737 · КФО 4","2026-01-01","руб.",
            "https://sgspu.ru/sveden/files/mem/Otchet_ob_ispolnenii_uchreghdeniem_PFXD_%28KFO_4%29_na_01.01.2026.pdf",
            "90e8dabc7c0204bb98812c53514ee4a510907e90ea7a50ca5abbbbf2f3b676f8"),
    "ubs": ("UBS Group · Pillar 3 за I квартал","2026-03-31","%",
            "https://www.ubs.com/content/dam/assets/cc/investor-relations/quarterlies/2026/1q26/pillar-3-1q26.pdf",
            "bb7e8963d216a4374c55ebf4e3ed6de9d88770c2040e56460ce401213aaa6355"),
    "135": ("Банк России · форма 0409135","2026-10-01","%",
            "https://www.cbr.ru/vfs/credit/forms/135-20261001.rar",
            "c4c2bed945f50ebfa4fc4a6d324e646c3d9a42acb36735cf657be7c63f2956b2"),
    "805": ("Банк России · форма 0409805","2026-10-01","%",
            "https://www.cbr.ru/vfs/credit/forms/805-20261001.rar",
            "6195b844d7029ecfc3df5b5d3a872e9c65f402849a4fc1aef501a66bcc9084d4"),
}


def amounts(text):
    return dict(item.split("=") for item in text.split())


# The company's own sublines are not automatically additive. In particular
# cash outflows 4126 and 4324 differ from the standard template.
MTS=amounts("""
1110=121451344 1150=412195028 1160=754878 1170=793447560 1190=53191174 1100=1381039984
1210=4963931 1220=7140900 1230=48396420 1240=71599843 1250=7076512 1260=1416487
1200=140594093 1600=1521634077 1310=199838 1320=-32673 1340=33093089 1350=14640819
1360=30996 1370=78309323 1300=126241392 1410=581697874 1420=891000 1430=1279846
1450=165110549 1400=748979269 1510=394064198 1520=213022941 1540=15242541 1550=24083736
1500=646413416 1700=1521634077
2110=476837411 2120=-226848674 2100=249988737 2210=-72970721 2220=-72441398 2200=104576618
2310=54877246 2320=29589478 2330=-183657184 2340=11187696 2350=-3174680 2300=13399174
2410=10058685 2411=-706586 2412=10765271 2460=2567977 2400=26025836 2510=42881920
2520=-515223 2530=-9565456 2500=58827077
4110=434815874 4111=430547924 4114=514082 4119=3753868 4120=-368655165 4121=-130330482
4122=-56996461 4123=-160223458 4124=-590677 4126=-11942142 4129=-8571945 4100=66160709
4210=201548400 4211=737215 4213=182787642 4214=18023543 4220=-358412425 4221=-85259704
4222=-15410367 4223=-239493287 4224=-5375963 4229=-12873104 4200=-156864025
4310=752764462 4311=744477246 4312=8287216 4320=-670193245 4323=-596414983
4322=-59631239 4324=-14147023 4300=82571217 4400=-8132099 4450=15228702 4500=7076512 4490=-20091
""")
GRANT=amounts("""
010_c4=489170010.00 010_c5=489170010.00 010_c9=489170010.00
200_c4=491646269.09 200_c5=491055636.01 200_c7=206297.78 200_c9=491261933.79 200_c10=384335.30
450_c4=-2476259.09 450_c5=-1885626.01 450_c7=-206297.78 450_c9=-2091923.79
500_c4=2476259.09 500_c5=1885626.01 500_c7=206297.78 500_c9=2091923.79 500_c10=384335.30
700_c5=-261853.16 700_c9=-261853.16
710_c5=-525178246.03 710_c6=-276350.66 710_c7=-251496.63 710_c9=-525706093.32
720_c5=524916392.87 720_c6=276350.66 720_c7=251496.63 720_c9=525444240.16
730_c5=-206297.78 730_c7=206297.78
731_c5=23350.96 731_c6=276350.66 731_c7=229648.74 731_c9=529350.36
732_c5=-229648.74 732_c6=-276350.66 732_c7=-23350.96 732_c9=-529350.36
""")
BANK=amounts("Н1.0=13.248 Н2=55.893 Н1.2=10.290 Н4=64.159 Н1.1=10.048 Н3=96.281")
GROUP=amounts("Н20.0=13.67 Н20.1=10.65 Н20.2=10.90 Н26=106.63")
KM1=amounts("CET1=14.65 TIER1=19.38 TOTAL_CAPITAL=19.38 LEVERAGE=5.86 LCR=177.83 NSFR=116.93")


def dataset(spec):
    scope,code=spec["scope"],spec["code"]
    if scope=="ifrs_ru" and code=="cash_flow":
        return "mts_ifrs","с. 14–15 файла · 2025 год · группа",dict(
            cash_opening="109776",operating_net="274431",investing_net="-321939",financing_net="15927",
            fx_effect="-229",cash_closing="77966")
    if scope in ("balance","profits","flow"):
        page={"balance":9,"profits":10,"flow":12}[scope]
        return "mts",f"с. {page} · колонка за 2025 год",MTS
    if scope=="f0503737":
        pages=sorted({{"010":1,"200":2,"450":5,"500":6}.get(key[:3],7) for key in spec["fields"]})
        return "budget","с. "+", ".join(map(str,pages))+" · графа указана после c",GRANT
    if scope=="basel":
        detail="среднее за квартал" if code=="LCR" else "конец квартала"
        return "ubs","с. 7 · KM1 · первая колонка · "+detail,KM1
    if scope in ("universal","systemic"):
        if code=="Н27":
            return "135","092026_135_3.dbf · REGN 963 · C2_3",{"Н27":"103.275"}
        return "135","092026_135_3.dbf · REGN 1481 · C2_3",BANK
    if scope in ("group","systemic_group"):
        field={"Н20.2":"H20_2"}.get(code,code.replace("Н","H"))
        return "805","PN8052609.dbf · REGN_GKO 1481 · "+field,GROUP
    return None
