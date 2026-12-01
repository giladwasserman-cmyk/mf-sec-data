"""Checks of the parts that changed for the SEC rerun: reading the public file,
market value with later splits, joining by CIK, and the stock-list counts."""
import math
import os
import sys
from collections import Counter
from datetime import date
from types import SimpleNamespace as NS

here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(here, "..", "mock"), os.path.join(here, "..", "sec")]
import AlgorithmImports as A                                       # noqa: E402
import main as m                                                   # noqa: E402

CSV = """review,cik,period,oi,ca,cl,cash,std,nppe,debt,pref,mino,shares,ssrc
2015-01-02,1,20140930,500000000,900000000,400000000,100000000,50000000,600000000,300000000,0,0,100000000,bs
2015-01-02,2,20140930,,900000000,400000000,100000000,50000000,600000000,300000000,0,0,50000000,bs
2015-01-02,3,20140930,300000000,800000000,300000000,0,0,,0,0,0,,-
2015-04-01,1,20141231,520000000,900000000,400000000,100000000,50000000,600000000,300000000,0,0,100000000,bs
"""


class Sym:
    def __init__(self, value, listed=date(2000, 1, 1)):
        self.value = value
        self.id = NS(date=NS(date=lambda: listed))


def algo():
    a = m.MagicFormulaTest.__new__(m.MagicFormulaTest)
    a.snaps, a.snap_month, a.sec_year, a.sec, a.cik_attr = {}, None, None, {}, None
    a.downloads = []
    a.download = lambda url: (a.downloads.append(url), CSV)[1]
    a.logs = []
    return a


def fund(ticker, cik, price, split=1.0, mcap=5e9, sector=310, primary=True,
         listed=date(2000, 1, 1), exchange="NYS"):
    sym = Sym(ticker, listed)
    return NS(symbol=sym, price=price, split_factor=split, market_cap=mcap,
              has_fundamental_data=True, dollar_volume=1e8,
              security_reference=NS(exchange_id=exchange, security_type="ST00000001",
                                    is_depositary_receipt=False, is_primary_share=primary),
              company_reference=NS(cik=str(cik), primary_exchange_id=exchange,
                                   is_spac=False, is_shell_company=False,
                                   country_id="USA", company_id=f"c{cik}"),
              asset_classification=NS(morningstar_sector_code=sector))


def test_sec_file():
    a = algo()
    rows = a._sec_rows(date(2015, 1, 2))
    assert set(rows) == {1, 2, 3} and a.downloads == [m.SEC_URL.format(2015)]
    assert rows[1]["oi"] == 5e8 and rows[1]["period"] == date(2014, 9, 30)
    assert math.isnan(rows[2]["oi"]) and math.isnan(rows[3]["shares"])
    # same year: no second download; review found by month even if the day differs
    assert set(a._sec_rows(date(2015, 4, 2))) == {1} and len(a.downloads) == 1
    assert a._sec_rows(date(2015, 7, 1)) == {}


def test_split_multiple_and_value():
    a = algo()
    s = Sym("X")
    # 2-for-1 split in November: factor 0.5 before, 1.0 after
    a.snaps = {date(2014, 10, 1): {s: 0.5}, date(2014, 12, 1): {s: 1.0}}
    assert a._split_multiple(s, date(2014, 9, 30), 1.0) == 2.0
    assert a._split_multiple(s, date(2014, 11, 30), 1.0) == 1.0
    assert a._split_multiple(s, date(2015, 1, 31), 1.0) == 1.0     # no later snapshot
    assert a._split_multiple(Sym("Y"), date(2014, 9, 30), 1.0) == 1.0
    tally = Counter()
    f = NS(symbol=s, split_factor=1.0, market_cap=7e9)
    row = {"shares": 1e8, "period": date(2014, 9, 30), "ssrc": "classes2"}
    value, src = a._value(f, row, 20.0, tally)
    assert value == 4e9 and src == "classes2" and tally["split_adj"] == 1
    value, src = a._value(f, {"shares": math.nan}, 20.0, tally)
    assert value == 7e9 and src == "qc"
    assert a._value(f, None, 20.0, tally) == (7e9, "qc")


def test_screen_and_rank():
    a = algo()
    sec = a._sec_rows(date(2015, 1, 2))
    world = [
        fund("AAA", 1, 30.0),                     # 100M shares x 30 = 3B
        fund("BBB", 2, 40.0),                     # no operating income
        fund("CCC", 3, 10.0, mcap=2e9),           # no shares, no PPE: QC value
        fund("DDD", 4, 10.0, mcap=3e9),           # not in SEC file
        fund("EEE", 1, 5.0),                      # 100M x 5 = 0.5B: too small
        fund("FIN", 5, 10.0, sector=103),
        fund("NEW", 6, 10.0, listed=date(2014, 6, 1)),
        fund("AAB", 1, 31.0, primary=False),      # second class of company 1
    ]
    # EEE shares company 1's CIK but is too small; AAB is the non-primary class
    world[4].company_reference.company_id = "c1e"
    listed, raw, tally, codes = a._screen(world, date(2015, 1, 2), set(), sec)
    names = sorted(x.ticker for x in listed.values())
    assert names == ["AAA", "BBB", "CCC", "DDD"], names
    assert tally["no_sec"] == 1 and tally["sector"] == 1 and tally["new"] == 1
    assert tally["share_class"] == 1 and a.cik_attr == "cik"
    aaa = next(x for x in listed.values() if x.ticker == "AAA")
    assert aaa.mcap == 3e9 and aaa.cik == 1 and aaa.cash_source == "bs"
    picks, drops = m.rank(listed)
    assert [p.figures.ticker for p in picks] == ["AAA"]
    assert drops["no_oi"] == 2 and drops["no_ppe"] == 1
    p = picks[0]
    nwc = (9e8 - 1e8) - (4e8 - 5e7)
    assert p.nwc == nwc and abs(p.roc - 5e8 / (nwc + 6e8)) < 1e-12
    assert p.value == 3e9 + 3e8 - 1e8 and abs(p.ey - 5e8 / 3.2e9) < 1e-12
    line = m.top_line(date(2015, 1, 2), picks)
    assert line == "2015 AAA:1:3.0", line
    assert m.probe_line(date(2015, 1, 2), tally, listed, picks, drops, []).count("|") == 7


def test_snapshot_pruning():
    a = algo()
    s = Sym("X")
    for d in (date(2012, 12, 3), date(2014, 1, 2), date(2014, 2, 3)):
        a._snapshot(d, [NS(symbol=s, price=10.0, split_factor=1.0),
                        NS(symbol=Sym("Z"), price=0.0, split_factor=1.0)])
    assert sorted(a.snaps) == [date(2014, 1, 2), date(2014, 2, 3)]
    assert list(a.snaps[date(2014, 1, 2)]) == [s]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
