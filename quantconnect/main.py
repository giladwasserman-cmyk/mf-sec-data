# Magic Formula test on SEC filings. Rules: "Magic Formula test" tab of the
# trading rulebook, fixed before any run. One file. Company figures: public files
# in github.com/giladwasserman-cmyk/mf-sec-data (SEC filings, as filed);
# prices, stock list and index: QuantConnect.
# No orders: the code keeps the books, costs and tax included.
# Parameter "stage": probe (data check, no returns; default), dev (2012-2023),
# holdout (from 2024; only if dev passes tests 1 and 2).
# Holdings are "units" of split- and dividend-adjusted prices.
from AlgorithmImports import *
import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

START_CASH = 15000.0
PLACES, GROUPS = 20, 4
MIN_MCAP = 1e9
MIN_LISTED_DAYS = 365
EXCLUDED_SECTORS = (103, 104, 207)      # financials, real estate, utilities
OTHER_SECTORS = (101, 102, 205, 206, 308, 309, 310, 311)
FILL_SESSIONS = 5
COMMISSION_SHARE, COMMISSION_MIN = 0.01, 2.5
SLIPPAGE = 0.001                        # each side
TAX = 0.25                              # gains, and dividends on shares
FUND_DIV_TAX = 0.15                     # inside an Irish accumulating fund
SEC_URL = ("https://raw.githubusercontent.com/giladwasserman-cmyk/mf-sec-data/"
           "main/qc/qc_{}.csv")
SEC_FIELDS = ("oi", "ca", "cl", "cash", "std", "nppe", "debt", "pref", "mino",
              "shares")
STRATEGY = "Magic"
INDEX = "SPY"


# -- ranking
@dataclass
class Figures:
    """One company at one review. A missing number is NaN."""
    ticker: str
    mcap: float
    op_income: float                    # last 12 months
    current_assets: float
    current_liabilities: float
    net_ppe: float
    cash: float                         # cash and short-term investments
    short_debt: float
    total_debt: float
    preferred: float
    minority: float
    cash_source: str = "-"             # where the share count came from
    filed: object = None
    cik: int = 0


@dataclass
class Pick:
    symbol: object
    figures: Figures
    roc: float
    ey: float
    nwc: float
    value: float                        # company value
    score: int = 0


def _zero(x):
    return x if x == x else 0.0


def measures(x):
    """(reason for leaving out, (roc, earnings yield, nwc, company value))."""
    for reason, number in (("no_oi", x.op_income), ("no_ca", x.current_assets),
                           ("no_cl", x.current_liabilities), ("no_ppe", x.net_ppe)):
        if number != number:
            return reason, None
    if x.op_income <= 0:
        return "loss", None
    cash = _zero(x.cash)
    nwc = max(0.0, (x.current_assets - cash)
              - (x.current_liabilities - _zero(x.short_debt)))
    base = nwc + x.net_ppe
    value = (x.mcap + _zero(x.total_debt) + _zero(x.preferred)
             + _zero(x.minority) - cash)
    if not value > 0:
        return "no_value", None
    roc = x.op_income / base if base > 0 else math.inf
    return "", (roc, x.op_income / value, nwc, value)


def _positions(values):
    """Rank of each value, 1 = highest. Equal values share a rank."""
    out = {}
    for place, value in enumerate(sorted(values, reverse=True), 1):
        out.setdefault(value, place)
    return out


def rank(listed):
    """listed: {symbol: Figures}. Returns picks, best first, and exclusions."""
    drops, pool = Counter(), []
    for symbol, figures in listed.items():
        reason, result = measures(figures)
        if result is None:
            drops[reason] += 1
        else:
            pool.append(Pick(symbol, figures, *result))
    by_roc = _positions([p.roc for p in pool])
    by_ey = _positions([p.ey for p in pool])
    for p in pool:
        p.score = by_roc[p.roc] + by_ey[p.ey]
    pool.sort(key=lambda p: (p.score, -p.ey, p.figures.ticker, str(p.symbol)))
    return pool, drops


def due_group(day):
    """April reviews group 0, July 1, October 2, January 3."""
    return ((day.month - 1) // 3 - 1) % GROUPS


def plan_review(groups, ranking, due):
    """groups: {held symbol: group}. Returns sales and {new symbol: group}."""
    reviewed = [s for s, g in groups.items() if g == due]
    others = {s for s, g in groups.items() if g != due}
    places = len(reviewed) + PLACES - len(groups)
    picks = [s for s in ranking if s not in others][:max(places, 0)]
    chosen = set(picks)
    sales = [s for s in reviewed if s not in chosen]
    buys = {s: due for s in picks if s not in groups}
    return sales, buys


# -- bookkeeping
def commission(dollars, raw_price):
    shares = dollars / raw_price if raw_price > 0 else 0.0
    return max(COMMISSION_MIN, COMMISSION_SHARE * shares)


@dataclass
class StockPosition:
    units: float
    basis: float                        # cost for tax
    group: int
    last: float                         # latest adjusted price
    raw: float                          # latest unadjusted price, for fees


class StockAccount:
    def __init__(self):
        self.cash = START_CASH
        self.holdings = {}
        self.realized = 0.0             # net gain this calendar year
        self.carried = 0.0              # losses carried forward
        self.paid = defaultdict(float)
        self.trades = Counter()

    def buy(self, symbol, group, amount, price, raw):
        """Spend `amount`, fees included."""
        fee = commission(amount, raw)
        if not amount > fee or not price > 0:
            self.trades["no_cash"] += 1
            return
        units = (amount - fee) / (price * (1 + SLIPPAGE))
        self.cash -= amount
        self.holdings[symbol] = StockPosition(units, amount, group, price,
                                         raw if raw > 0 else price)
        self.paid["commission"] += fee
        self.paid["slippage"] += units * price * SLIPPAGE
        self.trades["buys"] += 1

    def _proceeds(self, p, price):
        gross = p.units * price
        fee = commission(gross, p.raw)
        return max(gross * (1 - SLIPPAGE) - fee, 0.0), fee, gross * SLIPPAGE

    def sell(self, symbol, price):
        p = self.holdings.pop(symbol)
        net, fee, slip = self._proceeds(p, price)
        self.cash += net
        self.realized += net - p.basis
        self.paid["commission"] += fee
        self.paid["slippage"] += slip
        self.trades["sells"] += 1

    def dividend(self, symbol, rate):
        """rate = dividend / previous close; tax comes out of the units."""
        p = self.holdings[symbol]
        gross = p.units * p.last * rate
        tax = TAX * gross
        p.units *= 1 - TAX * rate
        p.basis += gross - tax
        self.paid["dividend_tax"] += tax

    def settle_tax(self):
        """Year end. Cash may go below zero until a sale covers it."""
        if self.realized > 0:
            used = min(self.carried, self.realized)
            self.carried -= used
            tax = TAX * (self.realized - used)
            self.cash -= tax
            self.paid["tax"] += tax
        else:
            self.carried -= self.realized
        self.realized = 0.0

    def market_value(self):
        return self.cash + sum(p.units * p.last for p in self.holdings.values())

    def sale_value(self):
        """Value if everything were sold now, after costs and tax due."""
        total, gain = self.cash, self.realized
        for p in self.holdings.values():
            net = self._proceeds(p, p.last)[0]
            total += net
            gain += net - p.basis
        return total - TAX * max(gain - self.carried, 0.0)


class Fund:
    """An index fund held from the first day; minimum commission."""

    def __init__(self):
        self.units = self.last = 0.0

    def buy(self, price):
        self.units = (START_CASH - COMMISSION_MIN) / (price * (1 + SLIPPAGE))
        self.last = price

    def dividend(self, rate):
        self.units *= 1 - FUND_DIV_TAX * rate

    def market_value(self):
        return self.units * self.last

    def sale_value(self):
        net = self.market_value() * (1 - SLIPPAGE) - COMMISSION_MIN
        return net - TAX * max(net - START_CASH, 0.0)


@dataclass
class Orders:
    day: object                         # review day: fill at its open
    sales: list
    buys: dict
    sessions: int = 0
    budget: object = None


class Book:
    def __init__(self, funds):
        """funds: {symbol: name}, one of them named SPY."""
        self.fund_names = dict(funds)
        self.funds = {name: Fund() for name in funds.values()}
        self.portfolio = StockAccount()
        self.orders = None
        self.reviews = 0
        self.year = None                # set at the first session
        self.years = []                 # (year, {name: value as if sold})
        self.first_day = self.last_day = None
        self.peak, self.fall = {}, {}
        self.raw = {}
        self.pools, self.first_picks = [], []

    def held(self):
        return set(self.portfolio.holdings)

    def review(self, day, picks, raw):
        """Plan the orders for `day`. Returns the symbols that need prices."""
        holdings = self.portfolio.holdings
        self.raw.update(raw)
        for symbol, p in holdings.items():
            p.raw = raw.get(symbol, p.raw)
        ranking = [p.symbol for p in picks]
        if self.reviews == 0:
            top = ranking[:PLACES]
            sales, buys = [], {s: i % GROUPS for i, s in enumerate(top)}
            self.first_picks = [p.figures.ticker for p in picks[:PLACES]]
        else:
            groups = {s: p.group for s, p in holdings.items()}
            sales, buys = plan_review(groups, ranking, due_group(day))
        self.reviews += 1
        self.pools.append(len(ranking))
        self.orders = Orders(day, sales, buys)
        return set(holdings) | set(buys)

    # -- events
    def session(self, day, bars):
        """bars: {symbol: (open, close)} for one trading day."""
        orders = self.orders
        if orders is None or (self.year is None and day < orders.day):
            return
        if self.year is None:
            self.year, self.first_day = day.year, day
        self._roll(day)
        for symbol, name in self.fund_names.items():
            if symbol in bars and not self.funds[name].units:
                self.funds[name].buy(bars[symbol][0])
        if day >= orders.day and (orders.sales or orders.buys):
            self._fill(orders, bars)
        holdings = self.portfolio.holdings
        for symbol, (_, close) in bars.items():
            if symbol in holdings:
                holdings[symbol].last = close
            elif symbol in self.fund_names:
                self.funds[self.fund_names[symbol]].last = close
        self.last_day = day
        self._track()

    def _fill(self, orders, bars):
        portfolio, holdings = self.portfolio, self.portfolio.holdings
        orders.sessions += 1
        late = int(orders.sessions > 1)         # not at the review day's open
        for symbol in list(orders.sales):
            if symbol in bars:
                portfolio.sell(symbol, bars[symbol][0])
                portfolio.trades["late"] += late
                orders.sales.remove(symbol)
        if orders.budget is None:       # free cash, split equally
            orders.budget = (max(portfolio.cash, 0.0) / len(orders.buys)
                             if orders.buys else 0.0)
        for symbol, group in list(orders.buys.items()):
            if symbol in bars:
                price = bars[symbol][0]
                portfolio.buy(symbol, group, min(orders.budget, portfolio.cash),
                              price, self.raw.get(symbol, price))
                portfolio.trades["late"] += late
                del orders.buys[symbol]
        if orders.sessions >= FILL_SESSIONS:
            for symbol in orders.sales:         # no price: last one counts
                portfolio.sell(symbol, holdings[symbol].last)
                portfolio.trades["unpriced"] += 1
            portfolio.trades["unfilled"] += len(orders.buys)
            orders.sales, orders.buys = [], {}

    def delisted(self, symbol, day):
        if self.orders is not None:
            self.orders.buys.pop(symbol, None)
            if symbol in self.orders.sales:
                self.orders.sales.remove(symbol)
        if self.year is None:
            return
        self._roll(day)
        p = self.portfolio.holdings.get(symbol)
        if p is not None:
            self.portfolio.sell(symbol, p.last)
            self.portfolio.trades["delisted"] += 1

    def dividend(self, symbol, day, rate):
        if self.year is None:
            return
        self._roll(day)
        held = symbol in self.portfolio.holdings
        name = self.fund_names.get(symbol)
        if not (held or name):
            return
        if not 0 < rate < 1:
            self.portfolio.trades["bad_dividend"] += 1
        elif held:
            self.portfolio.dividend(symbol, rate)
        else:
            self.funds[name].dividend(rate)

    # -- records
    def values(self):
        out = {STRATEGY: self.portfolio.sale_value()}
        out.update({n: f.sale_value() for n, f in self.funds.items()})
        return out

    def _roll(self, day):
        if day.year > self.year:
            self.years.append((self.year, self.values()))
            self.portfolio.settle_tax()
            self.year = day.year

    def _track(self):
        """Largest fall of the account value, day by day."""
        now = {STRATEGY: self.portfolio.market_value()}
        now.update({n: f.market_value() for n, f in self.funds.items() if f.units})
        for name, value in now.items():
            peak = max(self.peak.get(name, START_CASH), value)
            self.peak[name] = peak
            self.fall[name] = min(self.fall.get(name, 0.0), value / peak - 1)

    def finish(self):
        if self.year is not None:
            self.years.append((self.year, self.values()))


# -- report
def mean_range(values, draws=10000, seed=1):
    """95% range of the average, by resampling the years."""
    r = random.Random(seed)
    n = len(values)
    means = sorted(sum(r.choice(values) for _ in range(n)) / n
                   for _ in range(draws))
    return means[int(0.025 * draws)], means[int(0.975 * draws) - 1]


def _verdict(ok):
    return "PASS" if ok else "FAIL"


def build_report(book, stage):
    """Returns log lines and a short summary."""
    if not book.years:
        return ["No trades: the run never reached a review."], {"Verdict": "none"}
    t, paid = book.portfolio.trades, book.portfolio.paid
    end = book.years[-1][1]
    span = max((book.last_day - book.first_day).days / 365.25, 1 / 365.25)
    growth = {n: (v / START_CASH) ** (1 / span) - 1 for n, v in end.items()}
    lines = [
        f"MAGIC {stage} | {book.first_day} to {book.last_day} | "
        f"reviews {book.reviews}",
        f"data: ranked {min(book.pools)}-{max(book.pools)} | buys {t['buys']} "
        f"sells {t['sells']} (delisted {t['delisted']}, no price {t['unpriced']}) "
        f"| late {t['late']} unfilled {t['unfilled']} no cash {t['no_cash']} bad "
        f"dividend {t['bad_dividend']} | held at end {len(book.portfolio.holdings)}",
        "Values: as if sold that day, after costs and tax",
        "year: Magic% SPY% gap | Magic$ SPY$"]
    before = {STRATEGY: START_CASH, INDEX: START_CASH}
    gaps = []
    for year, now in book.years:
        a = now[STRATEGY] / before[STRATEGY] - 1
        b = now[INDEX] / before[INDEX] - 1
        gaps.append(a - b)
        lines.append(f"{year}: {a:+.1%} {b:+.1%} {100 * (a - b):+.1f} | "
                     f"{now[STRATEGY]:,.0f} {now[INDEX]:,.0f}")
        before = now
    mine, spy = end[STRATEGY], end[INDEX]
    lines.append(
        f"END Magic ${mine:,.0f} ({growth[STRATEGY]:+.2%}/yr) | SPY ${spy:,.0f} "
        f"({growth[INDEX]:+.2%}/yr) | gap "
        f"{100 * (growth[STRATEGY] - growth[INDEX]):+.2f} points/yr")
    average = sum(gaps) / len(gaps)
    spread = ""
    if len(gaps) >= 5:
        low, high = mean_range(gaps)
        spread = f" (95% range {100 * low:+.1f} to {100 * high:+.1f})"
    lines.append(f"years ahead {sum(g > 0 for g in gaps)}/{len(gaps)} | average "
                 f"yearly gap {100 * average:+.1f} points{spread}")
    lines.append("largest fall: " + " ".join(
        f"{n} {v:.0%}" for n, v in book.fall.items()))
    lines.append("not required: " + " | ".join(
        f"{n} ${v:,.0f} ({growth[n]:+.2%}/yr)" for n, v in end.items()
        if n not in (STRATEGY, INDEX)))
    lines.append(f"paid: commission {paid['commission']:,.0f} slippage "
                 f"{paid['slippage']:,.0f} tax {paid['tax']:,.0f} dividend tax "
                 f"{paid['dividend_tax']:,.0f}")
    summary = {"Magic end value": f"{mine:,.0f}", "SPY end value": f"{spy:,.0f}"}

    if stage == "holdout":
        ok = mine > spy
        lines.append(f"TEST 3, ahead from 2024: {_verdict(ok)}")
        summary["Test 3"] = _verdict(ok)
    else:
        years = dict(book.years)
        if 2017 not in years or book.years[-1][0] != 2023:
            lines.append("INCOMPLETE: the run does not cover 2012-2023.")
            summary["Verdict"] = "incomplete"
        else:
            mid = years[2017]
            first = mid[STRATEGY] > mid[INDEX]
            ratio = mine / mid[STRATEGY]
            index_ratio = spy / mid[INDEX]
            second = ratio > index_ratio
            whole = mine > spy
            lines.append(f"TEST 1, ahead at end 2023: {_verdict(whole)}")
            lines.append(f"TEST 2a, 2012-17: ${mid[STRATEGY]:,.0f} vs "
                         f"${mid[INDEX]:,.0f}: {_verdict(first)}")
            lines.append(f"TEST 2b, 2018-23: x{ratio:.2f} vs x{index_ratio:.2f}: "
                         f"{_verdict(second)}")
            passed = whole and first and second
            lines.append("VERDICT: passes 1 and 2. Next: stage = holdout."
                         if passed else
                         "VERDICT: FAIL. The test ends: no variants, no retuning.")
            summary.update({"Test 1": _verdict(whole), "Test 2a": _verdict(first),
                            "Test 2b": _verdict(second)})
    lines.append("first picks: " + " ".join(book.first_picks))
    return lines, summary


PROBE_HEADER = (
    "A big | B out: exchange,type,spac,foreign,sector,nosector,new,class",
    "C listed,NYSE,noSEC | D out: noOI,noCA,noCL,noPPE,loss,value",
    "E ranked,base0 | F shares from: bs,classes,wavg,qc | split-adjusted | G absent",
    "Top 20 each January: ticker CIK marketvalue$B")


def probe_line(day, tally, listed, picks, drops, absent):
    """The data check for one review: counts only, no returns."""
    def join(values):
        return ",".join(str(v) for v in values)

    src = Counter(p.figures.cash_source[:7] for p in picks)
    return "|".join((
        f"{day} {tally['big']}",
        join(tally[k] for k in ("exchange", "type", "spac", "foreign", "sector",
                                "no_sector", "new", "share_class")),
        join((len(listed), tally["nyse"], tally["no_sec"])),
        join(drops[k] for k in ("no_oi", "no_ca", "no_cl", "no_ppe", "loss",
                                "no_value")),
        join((len(picks), sum(math.isinf(p.roc) for p in picks))),
        join((src["bs"], src["classes"], src["wavg"], src["qc"])),
        str(tally["split_adj"]),
        " ".join(absent) or "-"))


def top_line(day, picks):
    return f"{day.year} " + " ".join(
        f"{p.figures.ticker}:{p.figures.cik}:{p.figures.mcap / 1e9:.1f}"
        for p in picks[:PLACES])


# Morningstar has used both NYS and NYSE for the New York Stock Exchange
US_EXCHANGES = ("NYSE", "NYS", "NAS")
FUNDS = ("SPY", "RSP", "QQQ")
ANCHORS = ("MSFT", "JNJ", "PG", "WMT", "XOM")   # should always be listed
LATEST = date(2026, 11, 27)


class MagicFormulaTest(QCAlgorithm):

    def initialize(self):
        self.stage = self.get_parameter("stage", "probe").strip().lower()
        if self.stage not in ("probe", "dev", "holdout"):
            raise ValueError("stage must be probe, dev or holdout")
        year = 2024 if self.stage == "holdout" else 2012
        self.opening = date(year, 1, 1)
        self.closing = date(2023, 12, 31) if self.stage == "dev" else LATEST
        # Start early: split-factor snapshots must cover balance-sheet dates
        self.set_start_date(year - 1, 6, 1)
        self.set_end_date(self.closing.year, self.closing.month, self.closing.day)
        self.set_cash(int(START_CASH))

        self.universe_settings.resolution = Resolution.DAILY
        self.universe_settings.data_normalization_mode = DataNormalizationMode.ADJUSTED
        self.universe_settings.fill_forward = False
        funds = {}
        for ticker in FUNDS:
            symbol = self.add_equity(
                ticker, Resolution.DAILY, fill_forward=False,
                data_normalization_mode=DataNormalizationMode.ADJUSTED).symbol
            funds[symbol] = ticker
        self.spy = next(s for s, name in funds.items() if name == INDEX)
        self.set_benchmark(self.spy)
        self.book = Book(funds)
        self.reviewed = None
        # Data check: do prices and events arrive for the stocks picked?
        self.watch, self.watch_day = set(), None
        self.arrived, self.rates, self.delisted_seen = [], [], 0
        self.snaps, self.snap_month = {}, None
        self.sec_year, self.sec = None, {}
        self.cik_attr = None
        self.add_universe(self._select)

    # -- universe
    def _select(self, fundamental):
        """Ranks once a quarter, on the data of the evening before."""
        hours = self.securities[self.spy].exchange.hours
        day = hours.get_next_market_open(self.time, False).date()
        if (day.year, day.month) != self.snap_month:
            self.snap_month = (day.year, day.month)
            self._snapshot(day, fundamental)
        quarter = (day.year, (day.month - 1) // 3)
        if (quarter == self.reviewed or day < self.opening or day > self.closing
                or (self.stage == "probe" and quarter[1] != 0)):
            return Universe.UNCHANGED
        self.reviewed = quarter

        sec = self._sec_rows(day)
        listed, raw, tally, codes = self._screen(fundamental, day, self.book.held(), sec)
        picks, drops = rank(listed)
        if self.stage == "probe":
            return self._probe(day, listed, picks, drops, tally, codes)
        return list(self.book.review(day, picks, raw))

    def _probe(self, day, listed, picks, drops, tally, codes):
        if day.year == self.opening.year:
            self.log(f"exchange codes: {codes.most_common(6)} | CIK field: "
                     f"{self.cik_attr}")
            for line in PROBE_HEADER:
                self.log(line)
        names = {x.ticker for x in listed.values()}
        absent = [t for t in ANCHORS if t not in names]
        self.log(probe_line(day, tally, listed, picks, drops, absent))
        self.log(top_line(day, picks))
        # Subscribe the picks, only to see that their data arrive
        self.watch = {p.symbol for p in picks[:PLACES]}
        self.watch_day = day
        return list(self.watch)

    def _check_feed(self, day, data):
        for item in data.dividends.values():
            if item.symbol in self.watch:
                reference = float(item.reference_price)
                self.rates.append(float(item.distribution) / reference
                                  if reference > 0 else -1.0)
        for item in data.delistings.values():
            if item.symbol in self.watch and item.type == DelistingType.DELISTED:
                self.delisted_seen += 1
        if day is not None and day == self.watch_day:
            found = sum(bool(data.bars.contains_key(s)) for s in self.watch)
            self.arrived.append(f"{day.year}:{found}/{len(self.watch)}")

    # -- SEC figures
    def _snapshot(self, day, fundamental):
        """Split factor of every share on the first trading day of each month."""
        self.snaps[day] = {f.symbol: float(f.split_factor) for f in fundamental
                           if f.price > 0}
        for old in [d for d in self.snaps if (day - d).days > 400]:
            del self.snaps[old]

    def _split_multiple(self, symbol, period, now_factor):
        """Shares then x this = shares now, from splits since the balance sheet."""
        later = [d for d in self.snaps if d > period]
        if not later or not now_factor > 0:
            return 1.0
        then = self.snaps[min(later)].get(symbol)
        if not then or not then > 0:
            return 1.0
        return now_factor / then

    def _sec_rows(self, day):
        """{cik: figures} for this review, from the year's public file."""
        if self.sec_year != day.year:
            self.sec_year = day.year
            text = self.download(SEC_URL.format(day.year))
            if not text or not text.startswith("review,"):
                raise RuntimeError(f"SEC file for {day.year} did not download")
            self.sec = defaultdict(dict)
            lines = text.splitlines()
            head = lines[0].split(",")
            for line in lines[1:]:
                r = dict(zip(head, line.split(",")))
                review = date.fromisoformat(r["review"])
                vals = {k: (float(r[k]) if r[k] else math.nan) for k in SEC_FIELDS}
                vals["period"] = date(int(r["period"][:4]), int(r["period"][4:6]),
                                      int(r["period"][6:8]))
                vals["ssrc"] = r["ssrc"]
                self.sec[(review.year, review.month)][int(r["cik"])] = vals
        return self.sec.get((day.year, day.month), {})

    def _cik(self, company):
        if self.cik_attr is None:
            for name in ("cik", "CIK"):
                if hasattr(company, name):
                    self.cik_attr = name
                    break
            else:
                raise RuntimeError("No CIK field in company_reference")
        try:
            return int(str(getattr(company, self.cik_attr)).strip() or 0)
        except ValueError:
            return 0

    def _screen(self, fundamental, day, held, sec):
        """The stock list: {symbol: Figures}, raw prices, counts, codes."""
        tally, codes = Counter(), Counter()
        companies, raw = {}, {}
        for f in fundamental:
            symbol = f.symbol
            price = float(f.price)
            if symbol in held and price > 0:
                raw[symbol] = price
            if not f.has_fundamental_data or not price > 0:
                continue
            share, company = f.security_reference, f.company_reference
            cik = self._cik(company)
            row = sec.get(cik)
            mcap, source = self._value(f, row, price, tally)
            if not mcap > MIN_MCAP:
                continue
            tally["big"] += 1
            # The listing of this share; the company's exchange is the fallback
            exchange = share.exchange_id or company.primary_exchange_id
            codes[str(exchange)] += 1
            if exchange not in US_EXCHANGES:
                tally["exchange"] += 1
                continue
            if share.security_type != "ST00000001" or share.is_depositary_receipt:
                tally["type"] += 1
                continue
            if company.is_spac or company.is_shell_company:
                tally["spac"] += 1
                continue
            if company.country_id != "USA":
                tally["foreign"] += 1
                continue
            sector = f.asset_classification.morningstar_sector_code
            if sector in EXCLUDED_SECTORS:
                tally["sector"] += 1
                continue
            if sector not in OTHER_SECTORS:
                tally["no_sector"] += 1
                continue
            # id.date is the first day this share traded in the data
            if (day - symbol.id.date.date()).days < MIN_LISTED_DAYS:
                tally["new"] += 1
                continue
            key = company.company_id or symbol
            companies.setdefault(key, []).append((f, exchange, row, mcap, source, cik))

        listed = {}
        for shares in companies.values():
            # One share class per company: the primary one, else the most traded
            f, exchange, row, mcap, source, cik = max(shares, key=lambda x: (
                bool(x[0].security_reference.is_primary_share), x[0].dollar_volume))
            tally["share_class"] += len(shares) - 1
            tally["nyse"] += int(exchange != "NAS")
            tally["no_sec"] += int(row is None)
            listed[f.symbol] = self._figures(f, row, mcap, source, cik)
            raw[f.symbol] = float(f.price)
        return listed, raw, tally, codes

    def _value(self, f, row, price, tally):
        """SEC shares x later splits x price; else QuantConnect's value."""
        if row is not None and row["shares"] > 0:
            multiple = self._split_multiple(f.symbol, row["period"],
                                            float(f.split_factor))
            value = row["shares"] * multiple * price
            if value > MIN_MCAP and abs(multiple - 1) > 1e-6:
                tally["split_adj"] += 1
            return value, row["ssrc"]
        return float(f.market_cap), "qc"

    @staticmethod
    def _figures(f, row, mcap, source, cik):
        if row is None:
            row = {k: math.nan for k in SEC_FIELDS}
        return Figures(
            ticker=str(f.symbol.value), mcap=mcap, op_income=row["oi"],
            current_assets=row["ca"], current_liabilities=row["cl"],
            net_ppe=row["nppe"], cash=row["cash"], short_debt=row["std"],
            total_debt=row["debt"], preferred=row["pref"], minority=row["mino"],
            cash_source=source, filed=None, cik=cik)

    # -- data
    def on_data(self, data):
        day = (data.bars[self.spy].time.date()
               if data.bars.contains_key(self.spy) else None)
        if self.stage == "probe":
            self._check_feed(day, data)
            return
        events = []                         # (date, order, symbol, rate)
        for item in data.dividends.values():
            reference = float(item.reference_price)
            rate = float(item.distribution) / reference if reference > 0 else -1.0
            events.append((item.time.date(), 0, item.symbol, rate))
        for item in data.delistings.values():
            if item.type == DelistingType.DELISTED:
                events.append((item.time.date(), 1, item.symbol, 0.0))
        events.sort(key=lambda e: (e[0], e[1]))
        # Events dated up to this bar come before it, later ones after
        for event in events:
            if day is None or event[0] <= day:
                self._apply(event)
        if day is None:
            return
        self.book.session(day, {symbol: (float(bar.open), float(bar.close))
                                for symbol, bar in data.bars.items()})
        for event in events:
            if event[0] > day:
                self._apply(event)

    def _apply(self, event):
        when, kind, symbol, rate = event
        if kind == 0:
            self.book.dividend(symbol, when, rate)
        else:
            self.book.delisted(symbol, when)

    def on_end_of_algorithm(self):
        if self.stage == "probe":
            rates = sorted(self.rates)
            middle = rates[len(rates) // 2] if rates else 0.0
            self.log("prices on review day: " + " ".join(self.arrived))
            self.log(f"dividends on picks {len(rates)} median {middle:.2%} max "
                     f"{max(rates, default=0):.2%} bad "
                     f"{sum(not 0 < r < 1 for r in rates)} | delisted "
                     f"{self.delisted_seen}")
            return
        self.book.finish()
        lines, summary = build_report(self.book, self.stage)
        for line in lines:
            self.log(line)
        for name, value in summary.items():
            self.set_summary_statistic(name, str(value))
