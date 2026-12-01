"""Download one year of SEC Financial Statement Data Sets and keep only the
rows the Magic Formula test needs. Values are kept exactly as filed; each row
stays tied to its submission (adsh), whose filing date is in sub.

Usage: python scripts/extract.py YEAR OUTDIR
Needs env SEC_UA = "Name email" (SEC fair-access rule).
"""
import gzip
import io
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile

BASE = "https://www.sec.gov/files/dera/data/"

TAGS = {
    # operating profit and fallbacks
    "OperatingIncomeLoss",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
    "InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt",
    "InterestIncomeExpenseNonoperatingNet", "InterestIncomeExpenseNet",
    "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
    "CostsAndExpenses", "OperatingExpenses", "GrossProfit",
    # working capital
    "AssetsCurrent", "LiabilitiesCurrent",
    "CashAndCashEquivalentsAtCarryingValue", "Cash",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "CashCashEquivalentsAndShortTermInvestments",
    "ShortTermInvestments", "MarketableSecuritiesCurrent",
    "AvailableForSaleSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
    "HeldToMaturitySecuritiesCurrent", "TradingSecuritiesCurrent", "OtherShortTermInvestments",
    "ShortTermBorrowings", "DebtCurrent", "LongTermDebtCurrent", "CommercialPaper",
    "LongTermDebtAndCapitalLeaseObligationsCurrent", "CapitalLeaseObligationsCurrent",
    "FinanceLeaseLiabilityCurrent", "LinesOfCreditCurrent", "NotesPayableCurrent",
    "OtherLongTermDebtCurrent", "ConvertibleNotesPayableCurrent",
    # fixed assets
    "PropertyPlantAndEquipmentNet",
    "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization",
    "PropertyPlantAndEquipmentGross",
    "AccumulatedDepreciationDepletionAndAmortizationPropertyPlantAndEquipment",
    "OilAndGasPropertyFullCostMethodNet", "OilAndGasPropertySuccessfulEffortMethodNet",
    "MineralPropertiesNet",
    # company value
    "LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations",
    "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
    "DebtInstrumentCarryingAmount", "LongTermNotesPayable", "SeniorNotes",
    "ConvertibleNotesPayable", "ConvertibleLongTermNotesPayable", "OtherLongTermDebtNoncurrent",
    "CapitalLeaseObligationsNoncurrent", "FinanceLeaseLiabilityNoncurrent",
    "LongTermLineOfCredit", "SecuredDebt", "UnsecuredDebt",
    "PreferredStockValue", "PreferredStockValueOutstanding",
    "TemporaryEquityCarryingAmountAttributableToParent",
    "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
    "MinorityInterest", "RedeemableNoncontrollingInterestEquityCarryingAmount",
    "RedeemableNoncontrollingInterestEquityCommonCarryingAmount",
    # shares and checks
    "EntityCommonStockSharesOutstanding", "EntityPublicFloat",
    "CommonStockSharesOutstanding", "WeightedAverageNumberOfDilutedSharesOutstanding",
    "WeightedAverageNumberOfSharesOutstandingBasic",
    "Assets", "Liabilities", "StockholdersEquity", "LiabilitiesAndStockholdersEquity",
    "NetIncomeLoss", "DepreciationDepletionAndAmortization",
}
PREFIXES = ("OilAndGasProperty", "CapitalizedCostsOilAndGas", "MineralProperties")
SUB_COLS = ["adsh", "cik", "name", "sic", "countryba", "stprba", "form", "period",
            "fy", "fp", "filed", "accepted", "prevrpt", "afs", "fye", "instance"]
NUM_COLS = ["adsh", "tag", "version", "ddate", "qtrs", "uom", "segments", "coreg", "value"]


def fetch(url, path, ua):
    for attempt in range(6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=600) as r, open(path, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            print(f"  HTTP {e.code} on {url}, retry {attempt}", flush=True)
        except Exception as e:  # network hiccup
            print(f"  {e!r} on {url}, retry {attempt}", flush=True)
        time.sleep(15 * (attempt + 1))
    raise RuntimeError(f"failed: {url}")


def member(z, name):
    for n in z.namelist():
        if n.lower().rsplit("/", 1)[-1] == name:
            return n
    return None


def lines(z, name):
    with z.open(member(z, name)) as raw:
        for line in io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="\n"):
            yield line.rstrip("\r\n").split("\t")


def do_quarter(q, out, ua):
    year = int(q[:4])
    tmp = f"/tmp/{q}.zip"
    urls = []
    if year <= 2024:
        urls.append(BASE + f"financial-statement-data-sets-archive/{q}-archive.zip")
    urls.append(BASE + f"financial-statement-data-sets/{q}.zip")
    got = None
    for u in urls:
        if fetch(u, tmp, ua):
            got = u
            break
    if not got:
        return f"{q}\tmissing\n"
    stats = [q, got.rsplit("/", 1)[-1], str(os.path.getsize(tmp))]
    with zipfile.ZipFile(tmp) as z:
        it = lines(z, "sub.txt")
        head = next(it)
        idx = [head.index(c) if c in head else None for c in SUB_COLS]
        n = 0
        with gzip.open(f"{out}/sub/{q}.tsv.gz", "wt", encoding="utf-8") as f:
            f.write("\t".join(SUB_COLS) + "\n")
            for row in it:
                f.write("\t".join(row[i] if i is not None and i < len(row) else "" for i in idx) + "\n")
                n += 1
        stats.append(f"subs={n}")
        it = lines(z, "num.txt")
        head = next(it)
        stats.append("numcols=" + ",".join(head))
        idx = [head.index(c) if c in head else None for c in NUM_COLS]
        ti = head.index("tag")
        total = kept = 0
        with gzip.open(f"{out}/num/{q}.tsv.gz", "wt", encoding="utf-8") as f:
            f.write("\t".join(NUM_COLS) + "\n")
            for row in it:
                total += 1
                if len(row) > ti and (row[ti] in TAGS or row[ti].startswith(PREFIXES)):
                    f.write("\t".join(row[i] if i is not None and i < len(row) else "" for i in idx) + "\n")
                    kept += 1
        stats += [f"numrows={total}", f"kept={kept}"]
    os.remove(tmp)
    return "\t".join(stats) + "\n"


def main():
    year, out = sys.argv[1], sys.argv[2]
    ua = os.environ.get("SEC_UA", "").strip()
    if "@" not in ua:
        sys.exit("SEC_UA secret is missing: add it in Settings > Secrets and variables > Actions")
    for d in ("sub", "num", "stats"):
        os.makedirs(f"{out}/{d}", exist_ok=True)
    with open(f"{out}/stats/{year}.txt", "w") as s:
        for k in (1, 2, 3, 4):
            q = f"{year}q{k}"
            print(q, flush=True)
            s.write(do_quarter(q, out, ua))
            s.flush()
            time.sleep(2)


if __name__ == "__main__":
    main()
