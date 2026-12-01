"""Build point-in-time Magic Formula inputs from the extracted SEC data.

For each review (first trading day of Jan/Apr/Jul/Oct), each company's latest
10-K/10-Q accepted before that day is used, with only figures filed by then.
Field rules are fixed in the rules doc ("SEC fields: fixed 1 December 2026").

Usage: python scripts/build.py DATA_DIR OUT_DIR
"""
import csv
import datetime as dt
import glob
import gzip
import os
import re
import sys
from collections import defaultdict

FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A", "10-KT", "10-QT", "10-KT/A", "10-QT/A"}
CLASS_SEG = re.compile(r"^ClassOfStock=[^;=]+;$")
# Data-check fixes, 1 December 2026 (see the rules doc)
LP_NAME = re.compile(r"\bL\.?\s?P\.?$")
MIN_ASSETS = 1e7   # total assets below $10M: the filing's scale is wrong

BAL = {  # balance-sheet tags used (qtrs 0, at the filing's period date)
    "AssetsCurrent", "LiabilitiesCurrent",
    "CashCashEquivalentsAndShortTermInvestments", "CashAndCashEquivalentsAtCarryingValue", "Cash",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesCurrent",
    "AvailableForSaleSecuritiesDebtSecuritiesCurrent", "HeldToMaturitySecuritiesCurrent",
    "TradingSecuritiesCurrent", "OtherShortTermInvestments",
    "DebtCurrent", "LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "ShortTermBorrowings", "CommercialPaper", "LinesOfCreditCurrent", "NotesPayableCurrent",
    "CapitalLeaseObligationsCurrent", "FinanceLeaseLiabilityCurrent", "OtherLongTermDebtCurrent",
    "ConvertibleNotesPayableCurrent",
    "PropertyPlantAndEquipmentNet",
    "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization",
    "PropertyPlantAndEquipmentGross", "AccumulatedDepreciationDepletionAndAmortizationPropertyPlantAndEquipment",
    "OilAndGasPropertyFullCostMethodNet", "OilAndGasPropertySuccessfulEffortMethodNet", "MineralPropertiesNet",
    "CapitalizedCostsOilAndGasProducingActivitiesNet", "OilAndGasPropertyTotalEvaluatedPropertiesNet",
    "OilAndGasPropertyFullCostMethodGross", "OilAndGasPropertyFullCostMethodAccumulatedDepletionAndImpairment",
    "OilAndGasPropertyFullCostMethodDepletion",
    "OilAndGasPropertySuccessfulEffortMethodGross",
    "OilAndGasPropertySuccessfulEffortMethodAccumulatedDepreciationDepletionAndAmortization",
    "OilAndGasPropertySuccessfulEffortMethodAccumulatedDepreciationDepletionAmortizationAndImpairment",
    "Assets",
    "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations", "LongTermDebt",
    "LongTermNotesPayable", "SeniorNotes", "ConvertibleNotesPayable", "ConvertibleLongTermNotesPayable",
    "OtherLongTermDebtNoncurrent", "LongTermLineOfCredit",
    "CapitalLeaseObligationsNoncurrent", "FinanceLeaseLiabilityNoncurrent",
    "PreferredStockValue", "PreferredStockValueOutstanding", "TemporaryEquityCarryingAmountAttributableToParent",
    "MinorityInterest", "RedeemableNoncontrollingInterestEquityCarryingAmount",
    "CommonStockSharesOutstanding",
}
FLOW = {"OperatingIncomeLoss", "WeightedAverageNumberOfSharesOutstandingBasic"}


def d8(s):
    return dt.date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def easter(y):
    a = y % 19; b = y // 100; c = y % 100; d = b // 4; e = b % 4
    f = (b + 8) // 25; g = (b - f + 1) // 3; h = (19 * a + b - d - g + 15) % 30
    i = c // 4; k = c % 4; l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mo = (h + l - 7 * m + 114) // 31; da = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(y, mo, da)


def first_trading_day(y, m):
    hol = {dt.date(y, 1, 1), dt.date(y, 7, 4), easter(y) - dt.timedelta(days=2)}
    if dt.date(y, 1, 1).weekday() == 6:
        hol.add(dt.date(y, 1, 2))
    if dt.date(y, 7, 4).weekday() == 6:
        hol.add(dt.date(y, 7, 5))
    if y == 2025:
        hol.add(dt.date(2025, 1, 9))  # national day of mourning
    d = dt.date(y, m, 1)
    while d.weekday() >= 5 or d in hol:
        d += dt.timedelta(days=1)
    return d


def months_back(d, n):
    y, m = d.year, d.month - n
    while m <= 0:
        m += 12; y -= 1
    last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, m, min(d.day, last))


def load(data):
    subs = {}
    for p in sorted(glob.glob(f"{data}/sub/*.tsv.gz")):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
                if r["form"] not in FORMS or not r["period"] or not r["accepted"]:
                    continue
                subs[r["adsh"]] = dict(
                    cik=int(r["cik"]), form=r["form"], period=d8(r["period"]),
                    accepted=dt.datetime.strptime(r["accepted"][:19], "%Y-%m-%d %H:%M:%S"),
                    filed=d8(r["filed"]), name=r["name"].replace(",", " "), sic=r["sic"])
    bal = defaultdict(dict)       # adsh -> tag -> value (no segment, at period)
    cls = defaultdict(dict)       # adsh -> class -> shares (at period)
    flow = defaultdict(list)      # (cik, tag) -> [(ddate, qtrs, value, accepted, adsh)]
    for p in sorted(glob.glob(f"{data}/num/*.tsv.gz")):
        with gzip.open(p, "rt", encoding="utf-8") as f:
            next(f)
            for line in f:
                a, tag, ver, ddate, qtrs, uom, seg, coreg, val = line.rstrip("\n").split("\t")[:9]
                s = subs.get(a)
                if s is None or coreg or not val or ver.startswith("0"):
                    continue
                if tag in BAL and qtrs == "0":
                    if d8(ddate) != s["period"]:
                        continue
                    if not seg:
                        bal[a].setdefault(tag, float(val))
                    elif tag == "CommonStockSharesOutstanding" and CLASS_SEG.match(seg):
                        cls[a].setdefault(seg, float(val))
                elif tag in FLOW and not seg and qtrs in ("1", "2", "3", "4"):
                    flow[(s["cik"], tag)].append((d8(ddate), int(qtrs), float(val), s["accepted"], a))
        print("loaded", p, len(bal), flush=True)
    return subs, bal, cls, flow


def pick(b, *tags):
    for t in tags:
        if t in b:
            return b[t]
    return None


def s0(*vals):
    return sum(v for v in vals if v is not None)


def balance(b, cl):
    cash = pick(b, "CashCashEquivalentsAndShortTermInvestments")
    if cash is None:
        c = pick(b, "CashAndCashEquivalentsAtCarryingValue", "Cash",
                 "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents")
        sti = pick(b, "ShortTermInvestments", "MarketableSecuritiesCurrent")
        if sti is None:
            sti = s0(pick(b, "AvailableForSaleSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
                     b.get("HeldToMaturitySecuritiesCurrent"), b.get("TradingSecuritiesCurrent"),
                     b.get("OtherShortTermInvestments"))
        cash = s0(c, sti)
    std = pick(b, "DebtCurrent")
    lease_cur_in = False
    if std is None:
        ltdc = b.get("LongTermDebtAndCapitalLeaseObligationsCurrent")
        if ltdc is not None:
            lease_cur_in = True
        else:
            ltdc = s0(b.get("LongTermDebtCurrent"), b.get("OtherLongTermDebtCurrent"),
                      b.get("ConvertibleNotesPayableCurrent"))
        stb = b.get("ShortTermBorrowings")
        if stb is None:
            stb = s0(b.get("CommercialPaper"), b.get("LinesOfCreditCurrent"), b.get("NotesPayableCurrent"))
        std = ltdc + stb
        if not lease_cur_in:
            std += s0(b.get("CapitalLeaseObligationsCurrent"), b.get("FinanceLeaseLiabilityCurrent"))
    nppe = pick(b, "PropertyPlantAndEquipmentNet",
                "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization")
    if nppe is None and "PropertyPlantAndEquipmentGross" in b:
        nppe = b["PropertyPlantAndEquipmentGross"] - b.get(
            "AccumulatedDepreciationDepletionAndAmortizationPropertyPlantAndEquipment", 0.0)
    og = []
    full = pick(b, "OilAndGasPropertyFullCostMethodNet")
    if full is None and "OilAndGasPropertyFullCostMethodGross" in b:
        full = b["OilAndGasPropertyFullCostMethodGross"] - abs(pick(
            b, "OilAndGasPropertyFullCostMethodAccumulatedDepletionAndImpairment",
            "OilAndGasPropertyFullCostMethodDepletion") or 0.0)
    se = pick(b, "OilAndGasPropertySuccessfulEffortMethodNet")
    if se is None and "OilAndGasPropertySuccessfulEffortMethodGross" in b:
        se = b["OilAndGasPropertySuccessfulEffortMethodGross"] - abs(pick(
            b, "OilAndGasPropertySuccessfulEffortMethodAccumulatedDepreciationDepletionAndAmortization",
            "OilAndGasPropertySuccessfulEffortMethodAccumulatedDepreciationDepletionAmortizationAndImpairment") or 0.0)
    if full is None and se is None:
        full = pick(b, "CapitalizedCostsOilAndGasProducingActivitiesNet", "OilAndGasPropertyTotalEvaluatedPropertiesNet")
    og = [v for v in (full, se, b.get("MineralPropertiesNet")) if v is not None]
    og_added = False
    if og and sum(og) > 0:
        if nppe is None:
            nppe, og_added = sum(og), True
        elif sum(og) > nppe:
            nppe, og_added = nppe + sum(og), True
    lease_nc_in = False
    ltd = pick(b, "LongTermDebtNoncurrent")
    if ltd is None and "LongTermDebtAndCapitalLeaseObligations" in b:
        ltd, lease_nc_in = b["LongTermDebtAndCapitalLeaseObligations"], True
    if ltd is None and "LongTermDebt" in b:
        ltd = b["LongTermDebt"] - b.get("LongTermDebtCurrent", 0.0)
    if ltd is None:
        ltd = s0(b.get("LongTermNotesPayable"), b.get("SeniorNotes"),
                 pick(b, "ConvertibleLongTermNotesPayable", "ConvertibleNotesPayable"),
                 b.get("OtherLongTermDebtNoncurrent"), b.get("LongTermLineOfCredit"))
    if not lease_nc_in:
        ltd += s0(b.get("CapitalLeaseObligationsNoncurrent"), b.get("FinanceLeaseLiabilityNoncurrent"))
    pref = s0(pick(b, "PreferredStockValue", "PreferredStockValueOutstanding"),
              b.get("TemporaryEquityCarryingAmountAttributableToParent"))
    mino = s0(b.get("MinorityInterest"), b.get("RedeemableNoncontrollingInterestEquityCarryingAmount"))
    if "CommonStockSharesOutstanding" in b and b["CommonStockSharesOutstanding"] > 0:
        sh, src = b["CommonStockSharesOutstanding"], "bs"
    elif cl:
        sh, src = sum(cl.values()), f"classes{len(cl)}"
    else:
        sh, src = None, ""
    return dict(ca=b["AssetsCurrent"], cl=b.get("LiabilitiesCurrent"), cash=cash, std=std,
                nppe=nppe, debt=std + ltd, pref=pref, mino=mino, shares=sh, shares_src=src, og_added=og_added)


BAD = set()


def near(facts, target, qtrs, cutoff, tol=7):
    """Latest-accepted value for a period ending near target, filed before cutoff."""
    best = None
    for d, q, v, acc, a in facts:
        if q == qtrs and acc < cutoff and abs((d - target).days) <= tol and a not in BAD:
            if best is None or acc > best[0]:
                best = (acc, v)
    return None if best is None else best[1]


def ttm(facts, s, adsh):
    """12-month operating income from one filing, plus the last annual figure."""
    P = s["period"]
    own = [(d, q, v) for d, q, v, acc, a in facts if a == adsh]
    at_p = {q: v for d, q, v in own if abs((d - P).days) <= 7}
    if 4 in at_p:
        return at_p[4], "fy"
    if not at_p:
        return None, "no_oi"
    k = max(at_p)
    ytd = at_p[k]
    prior = [v for d, q, v in own if q == k and abs((d - months_back(P, 12)).days) <= 7]
    if not prior:
        return None, "no_prior_ytd"
    annual = near(facts, months_back(P, 3 * k), 4, s["accepted"] + dt.timedelta(seconds=1))
    if annual is None:
        return None, "no_annual"
    return annual + ytd - prior[0], f"ytd{k}"


def main():
    data, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    subs, bal, cls, flow = load(data)
    sizes = defaultdict(list)
    for a, b in bal.items():
        total = b.get("Assets", b.get("AssetsCurrent"))
        if total is not None:
            sizes[subs[a]["cik"]].append((subs[a]["period"], total, a))
            if total < MIN_ASSETS:
                BAD.add(a)
    # Also wrong scale: total assets 100 times off the median of the same
    # company's other filings within two years
    for lst in sizes.values():
        for p, total, a in lst:
            near_ = sorted(t for q, t, x in lst if x != a and abs((q - p).days) <= 730 and t > 0)
            if len(near_) >= 2:
                mid = near_[len(near_) // 2]
                if total <= 0 or not 0.01 < total / mid < 100:
                    BAD.add(a)
    print("filings with wrong scale:", len(BAD), flush=True)
    by_cik = defaultdict(list)
    for a, s in subs.items():
        if a in bal and "AssetsCurrent" in bal[a]:
            by_cik[s["cik"]].append(a)
    for c in by_cik:
        by_cik[c].sort(key=lambda a: subs[a]["accepted"])
    cols = ["review", "cik", "adsh", "form", "period", "accepted", "oi", "oi_src", "ca", "cl", "cash",
            "std", "nppe", "debt", "pref", "mino", "shares", "shares_src", "wavg_basic", "name"]
    stats = open(f"{out}/build_stats.tsv", "w")
    stats.write("review\tfilings\twith_oi\tno_oi\tno_prior_ytd\tno_annual\tscale\tlp\tno_cl\tno_ppe\tno_shares\tog_added\n")
    cache = {}
    for y in range(2011, 2027):
        f = open(f"{out}/figs_{y}.csv", "w", newline="")
        w = csv.writer(f)
        w.writerow(cols)
        for m in (1, 4, 7, 10):
            R = first_trading_day(y, m)
            cutoff = dt.datetime.combine(R, dt.time(0, 0))
            if cutoff > dt.datetime(2026, 11, 30):
                continue
            cnt = defaultdict(int)
            for c, lst in by_cik.items():
                a = None
                for x in lst:          # sorted by acceptance time
                    if subs[x]["accepted"] >= cutoff:
                        break
                    if a is None or subs[x]["period"] >= subs[a]["period"]:
                        a = x
                if a is None or (R - subs[a]["filed"]).days > 200:
                    continue
                s = subs[a]
                cnt["filings"] += 1
                if a not in cache:
                    oi, src = ttm(flow.get((c, "OperatingIncomeLoss"), []), s, a)
                    name = re.sub(r"(\s*/[A-Z]{2,3}/?)+$", "", s["name"].strip())
                    if a in BAD:
                        oi, src = None, "scale"
                    elif LP_NAME.search(name):
                        oi, src = None, "lp"
                    bv = balance(bal[a], cls.get(a, {}))
                    wb = [v for d, q, v, acc, x in flow.get((c, "WeightedAverageNumberOfSharesOutstandingBasic"), [])
                          if x == a and abs((d - s["period"]).days) <= 7]
                    cache[a] = (oi, src, bv, min(wb) if wb else None)
                oi, src, bv, wb = cache[a]
                if oi is None:
                    cnt[src] += 1
                else:
                    cnt["with_oi"] += 1
                if bv["cl"] is None:
                    cnt["no_cl"] += 1
                if bv["nppe"] is None:
                    cnt["no_ppe"] += 1
                if bv["shares"] is None and wb is None:
                    cnt["no_shares"] += 1
                cnt["og_added"] += int(bv["og_added"])
                fmt = lambda v: "" if v is None else f"{v:.0f}"
                w.writerow([R.isoformat(), c, a, s["form"], s["period"].isoformat(),
                            s["accepted"].isoformat(sep=" "), fmt(oi), src,
                            fmt(bv["ca"]), fmt(bv["cl"]), fmt(bv["cash"]), fmt(bv["std"]), fmt(bv["nppe"]),
                            fmt(bv["debt"]), fmt(bv["pref"]), fmt(bv["mino"]), fmt(bv["shares"]),
                            bv["shares_src"], fmt(wb), s["name"][:40]])
            stats.write("\t".join([R.isoformat()] + [str(cnt[k]) for k in
                        ("filings", "with_oi", "no_oi", "no_prior_ytd", "no_annual", "scale", "lp", "no_cl", "no_ppe", "no_shares", "og_added")]) + "\n")
            stats.flush()
            print(R, dict(cnt), flush=True)
        f.close()


if __name__ == "__main__":
    main()
