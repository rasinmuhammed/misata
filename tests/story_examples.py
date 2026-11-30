"""The sentences the documentation shows, and what each one promises.

``documented_calls`` reads every literal first argument of
``misata.generate(`` and every ``--story "..."`` in the README, the PyPI
page, the quickstart and ``docs/``, together with every literal keyword
argument the example passes and, for a command, its ``--rows`` and
``--seed`` or the command's own default row count. ``EXAMPLES`` records, for each of those sentences, the
facts its own words state, so a test can hold the generated rows to them.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

#: Literal arguments that stand for "your sentence here" rather than a sentence.
PLACEHOLDERS = frozenset({"...", "…"})

_CALL_RE = re.compile(r"\bmisata[._]generate\(")
_STORY_RE = re.compile(r"--story\s+(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)')")
_ROWS_FLAG_RE = re.compile(r"(?:--rows|-n)\s+(\d[\d_]*)")
_SEED_FLAG_RE = re.compile(r"--seed\s+(\d+)")
_COMMAND_RE = re.compile(r"\bmisata\s+([a-z][a-z-]*)")

#: Row counts of the commands whose default differs from ``misata.generate``'s.
CLI_DEFAULT_ROWS = {"init": 1000, "dbt-seed": 1000}


@dataclass(frozen=True)
class DocumentedCall:
    """One place a documentation page runs a sentence, and how it runs it."""

    sentence: str
    path: str
    rows: int | None = None
    seed: int | None = None
    #: Every other literal keyword argument of the call, in the order written.
    options: tuple[tuple[str, Any], ...] = ()


def documented_files() -> list[Path]:
    """The pages whose examples readers copy: the top-level guides and ``docs/``."""
    top = [REPO_ROOT / name for name in ("README.md", "PYPI.md", "QUICKSTART.md")]
    docs = sorted(p for p in (REPO_ROOT / "docs").rglob("*.md")
                  if "superpowers" not in p.relative_to(REPO_ROOT / "docs").parts)
    return [p for p in top if p.exists()] + docs


def _closing_paren(text: str, open_at: int) -> int | None:
    """The index of the parenthesis that closes the one at ``open_at``, read as Python tokens."""
    starts = [0]
    for line in text[open_at:].splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    depth = 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text[open_at:]).readline):
            if tok.type != tokenize.OP or tok.string not in "()[]{}":
                continue
            depth += 1 if tok.string in "([{" else -1
            if depth == 0:
                row, col = tok.start
                return open_at + starts[row - 1] + col
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    return None


def _literal(node: ast.expr) -> tuple[bool, Any]:
    try:
        return True, ast.literal_eval(node)
    except ValueError:
        return False, None


def _python_call(text: str, match: re.Match[str], path: str) -> DocumentedCall | None:
    """The call starting at ``match`` when its first argument is a string literal."""
    open_at = match.end() - 1
    close_at = _closing_paren(text, open_at)
    if close_at is None:
        return None
    try:
        call = ast.parse("generate" + text[open_at:close_at + 1], mode="eval").body
    except SyntaxError:
        return None
    if not isinstance(call, ast.Call) or not call.args:
        return None
    first = call.args[0]
    if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
        return None
    kwargs = {k.arg: value for k in call.keywords if k.arg is not None
              for known, value in [_literal(k.value)] if known}
    rows, seed = kwargs.pop("rows", None), kwargs.pop("seed", None)
    return DocumentedCall(first.value, path, rows, seed, tuple(kwargs.items()))


def _command_line(text: str, at: int) -> str:
    """The shell command around ``at``, with backslash continuations joined."""
    start = text.rfind("\n", 0, at) + 1
    end = at
    while True:
        end = text.find("\n", end)
        if end == -1:
            end = len(text)
            break
        if not text[:end].rstrip(" ").endswith("\\"):
            break
        end += 1
    return text[start:end]


def _cli_call(text: str, match: re.Match[str], path: str) -> DocumentedCall:
    command = _command_line(text, match.start())
    rows = _ROWS_FLAG_RE.search(command)
    seed = _SEED_FLAG_RE.search(command)
    name = _COMMAND_RE.search(command)
    default_rows = CLI_DEFAULT_ROWS.get(name.group(1)) if name else None
    return DocumentedCall(match.group("dq") if match.group("dq") is not None else match.group("sq"),
                          path,
                          int(rows.group(1).replace("_", "")) if rows else default_rows,
                          int(seed.group(1)) if seed else None)


def _calls_in(path: Path) -> list[DocumentedCall]:
    text = path.read_text(encoding="utf-8")
    name = path.relative_to(REPO_ROOT).as_posix()
    calls = [c for m in _CALL_RE.finditer(text) if (c := _python_call(text, m, name)) is not None]
    calls += [_cli_call(text, m, name) for m in _STORY_RE.finditer(text)]
    return calls


def documented_calls(include_placeholders: bool = False) -> list[DocumentedCall]:
    """Every sentence the documentation runs, once per place it runs it."""
    calls = [c for p in documented_files() for c in _calls_in(p)]
    if include_placeholders:
        return calls
    return [c for c in calls if c.sentence.strip() not in PLACEHOLDERS]


def documented_sentences() -> dict[str, list[str]]:
    """Each documented sentence mapped to the pages that cite it."""
    cited: dict[str, list[str]] = {}
    for call in documented_calls():
        files = cited.setdefault(call.sentence, [])
        if call.path not in files:
            files.append(call.path)
    return cited


@dataclass(frozen=True)
class Expect:
    """What a sentence's own words state about the rows.

    ``counts`` maps a table to its stated row count. ``rates`` maps a
    ``(table, column)`` to the stated share of true rows. ``attributes`` maps
    a ``(table, column)`` to the labels its values must come from.
    ``directions`` holds ``(period, op, period)`` comparisons of the
    sentence's outcome curve, such as ``("Q4", ">", "Q3")``, and
    ``rate_directions`` holds ``(column, period, op, period)`` comparisons of
    a rate curve's share of rows, such as ``("is_fraud", "Q4", ">", "Q1")``.
    ``not_honored``
    lists the phrases a deliberately refused sentence must report as not
    honoured; it is empty for every sentence the documentation offers as
    working.
    """

    counts: dict[str, int] = field(default_factory=dict)
    rates: dict[tuple[str, str], float] = field(default_factory=dict)
    attributes: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    directions: list[tuple[str, str, str]] = field(default_factory=list)
    rate_directions: list[tuple[str, str, str, str]] = field(default_factory=list)
    not_honored: tuple[str, ...] = ()


EXAMPLES: dict[str, Expect] = {
    'SaaS startup with 500 users, monthly subscriptions, and 12% churn':
        Expect(counts={'users': 500}, rates={('users', 'churned'): 0.12},
               attributes={('subscriptions', 'billing_cycle'): {'monthly'}}),
    'SaaS startup with 500 users and 7% refund rate':
        Expect(counts={'users': 500}, not_honored=('7% refund rate',)),
    'A SaaS company with 1,000 customers':
        Expect(counts={'users': 1000}),
    'A SaaS company with 1000 users and monthly subscriptions':
        Expect(counts={'users': 1000}, attributes={('subscriptions', 'billing_cycle'): {'monthly'}}),
    'A fintech company with 2000 customers and banking transactions.':
        Expect(counts={'customers': 2000}),
    'A SaaS company with 1000 users':
        Expect(counts={'users': 1000}),
    'A marketplace with sellers':
        Expect(),
    'A SaaS company with 5k users':
        Expect(counts={'users': 5000}),
    'An ecommerce store with customers and orders':
        Expect(),
    'A B2B SaaS CRM with 500 companies and a full sales pipeline':
        Expect(counts={'companies': 500}),
    'B2B CRM with 500 companies and a sales pipeline':
        Expect(counts={'companies': 500}),
    'European B2B CRM with 500 companies':
        Expect(counts={'companies': 500}),
    'US enterprise software CRM with 300 companies':
        Expect(counts={'companies': 300}),
    'B2B CRM with 500 companies':
        Expect(counts={'companies': 500}),
    'A crypto trading platform with wallets, blockchain transactions, and token prices':
        Expect(),
    'An Ethereum DeFi protocol with wallets, swaps, and staking transactions':
        Expect(),
    'Multi-chain DEX with Ethereum and Polygon wallets':
        Expect(attributes={('wallets', 'chain'): {'ethereum', 'polygon'}}),
    'Solana DeFi protocol with wallet transactions':
        Expect(),
    'Crypto trading platform with 2k wallets':
        Expect(counts={'wallets': 2000}),
    'An ecommerce store with 10k customers':
        Expect(counts={'customers': 10000}),
    'Ecommerce store with 10k customers and 50k orders':
        Expect(counts={'customers': 10000, 'orders': 50000}),
    'Ecommerce store with 10k customers: Black Friday spike, steady growth through the year from $500k to $2M':
        Expect(counts={'customers': 10000}, directions=[('Nov', '>', 'Oct')]),
    'Brazilian ecommerce store with 5k customers':
        Expect(counts={'customers': 5000}),
    'UK online shop with 3k customers':
        Expect(counts={'customers': 3000}),
    'Ecommerce store with 10k customers':
        Expect(counts={'customers': 10000}),
    'An edtech platform with 5k students and 200 courses':
        Expect(counts={'students': 5000, 'courses': 200}),
    'An edtech platform with 5k students and programming courses':
        Expect(counts={'students': 5000}, attributes={('courses', 'category'): {'programming'}}),
    'Indian edtech platform with 5k students and coding courses':
        Expect(counts={'students': 5000}),
    'Global online learning platform with 10k students':
        Expect(counts={'students': 10000}),
    'EdTech platform with 5k students':
        Expect(counts={'students': 5000}),
    'A fintech with 2k customers and 3% fraud rate':
        Expect(counts={'customers': 2000}, rates={('transactions', 'is_fraud'): 0.03}),
    'Brazilian fintech with 2k customers, R$ transactions, CPF verification, 3% fraud rate':
        Expect(counts={'customers': 2000}, rates={('transactions', 'is_fraud'): 0.03}),
    'Fintech with 5k customers: 1% fraud in Q1 rising to 8% by Q4':
        Expect(counts={'customers': 5000}, rate_directions=[('is_fraud', 'Q4', '>', 'Q1')]),
    'German neo-bank with 3k customers, SEPA transactions':
        Expect(counts={'customers': 3000}),
    'US lending fintech with 5k customers, FICO scoring':
        Expect(counts={'customers': 5000}),
    'Indian fintech with UPI transactions and 2k customers':
        Expect(counts={'customers': 2000}),
    'Fintech with 5k customers and 2% fraud rate':
        Expect(counts={'customers': 5000}, rates={('transactions', 'is_fraud'): 0.02}),
    'A food delivery app with 500 restaurants, 2k customers, and 1k couriers':
        Expect(counts={'restaurants': 500, 'customers': 2000, 'couriers': 1000}),
    'Food delivery app in a major city with 300 restaurants and 1k orders':
        Expect(counts={'restaurants': 300, 'orders': 1000}),
    'Food delivery app in India with 200 restaurants in Mumbai and Delhi':
        Expect(counts={'restaurants': 200}),
    'UK food delivery platform with 150 restaurants in London':
        Expect(counts={'restaurants': 150}),
    'Food delivery platform with 500 restaurants':
        Expect(counts={'restaurants': 500}),
    'A competitive FPS game with 10k players and ranked matches':
        Expect(counts={'players': 10000}, attributes={('matches', 'game_mode'): {'ranked'}}),
    'An esports platform with 5k players and ranked matches':
        Expect(counts={'players': 5000}, attributes={('matches', 'game_mode'): {'ranked'}}),
    'MOBA game popular in Southeast Asia with 5k players':
        Expect(counts={'players': 5000}),
    'European esports platform with 3k players and ranked matches':
        Expect(counts={'players': 3000}, attributes={('matches', 'game_mode'): {'ranked'}}),
    'Competitive gaming platform with 5k players':
        Expect(counts={'players': 5000}),
    'A hospital with 500 patients and 50 doctors':
        Expect(counts={'patients': 500, 'doctors': 50}),
    'A tech company with 1000 employees and 4 departments':
        Expect(counts={'employees': 1000, 'departments': 4}),
    'A tech company with 1000 employees, monthly payroll, engineering and sales departments':
        Expect(counts={'employees': 1000}, attributes={('departments', 'name'): {'Engineering', 'Sales'}}),
    'Indian IT services company with 500 employees':
        Expect(counts={'employees': 500}),
    'German manufacturing company with 800 employees, EUR payroll':
        Expect(counts={'employees': 800}),
    'UK technology company with 300 employees, GBP payroll':
        Expect(counts={'employees': 300}),
    'Tech company with 1000 employees':
        Expect(counts={'employees': 1000}),
    'An insurance company with 2k customers, auto and home policies, and claims':
        Expect(counts={'customers': 2000}, attributes={('policies', 'policy_type'): {'auto', 'home'}}),
    'Personal lines insurance company with auto, home, and life policies':
        Expect(attributes={('policies', 'policy_type'): {'auto', 'home', 'life'}}),
    'US personal lines insurance with auto and home policies':
        Expect(attributes={('policies', 'policy_type'): {'auto', 'home'}}),
    'UK insurance company with 1k customers and auto and home policies':
        Expect(counts={'customers': 1000}, attributes={('policies', 'policy_type'): {'auto', 'home'}}),
    'Insurance company with 2k customers':
        Expect(counts={'customers': 2000}),
    'A logistics company with 200 drivers and 50k shipments':
        Expect(counts={'drivers': 200, 'shipments': 50000}),
    'A logistics company with 300 drivers, mixed fleet, 10k shipments':
        Expect(counts={'drivers': 300, 'shipments': 10000}),
    'German parcel delivery company with 200 drivers, EU routes':
        Expect(counts={'drivers': 200}),
    'Indian last-mile delivery company with 300 drivers':
        Expect(counts={'drivers': 300}),
    'Logistics company with 500 drivers':
        Expect(counts={'drivers': 500}),
    'A freelance marketplace with 500 sellers and 2000 buyers':
        Expect(counts={'sellers': 500, 'buyers': 2000}),
    'Marketplace with 1k sellers: Black Friday GMV spike, slow Q1':
        Expect(counts={'sellers': 1000}, directions=[('Nov', '>', 'Oct'), ('Q1', '<', 'Q2')]),
    'Brazilian ecommerce marketplace with 500 sellers':
        Expect(counts={'sellers': 500}),
    'Freelance platform in Southeast Asia with 300 sellers':
        Expect(counts={'sellers': 300}),
    'Freelance marketplace with 500 sellers':
        Expect(counts={'sellers': 500}),
    'A pharma research company with 200 employees and clinical trials':
        Expect(counts={'employees': 200}),
    'A pharma company with 200 employees, oncology and rare disease projects':
        Expect(counts={'employees': 200}),
    'European pharma research company with 150 employees':
        Expect(counts={'employees': 150}),
    'US oncology research company with clinical trials':
        Expect(),
    'Pharma company with 200 employees':
        Expect(counts={'employees': 200}),
    'A real estate agency with 500 properties and 50 agents':
        Expect(counts={'properties': 500, 'agents': 50}),
    'Real estate market with sales strong in Q2, Q3 dip':
        Expect(directions=[('Q2', '>', 'Q1'), ('Q3', '<', 'Q1')]),
    'UK real estate agency with 300 properties in London and Manchester':
        Expect(counts={'properties': 300}),
    'Australian real estate agency with 400 properties':
        Expect(counts={'properties': 400}),
    'Real estate market with 500 listings':
        Expect(counts={'properties': 500}),
    'A SaaS company with 5k users and 20% churn':
        Expect(counts={'users': 5000}, rates={('users', 'churned'): 0.2}),
    'SaaS startup: MRR $50k in January, Q3 slump, doubled by year end':
        Expect(directions=[('Q3', '<', 'Q2')]),
    'A German SaaS company with 2000 users, EUR pricing':
        Expect(counts={'users': 2000}),
    'A global SaaS with 10k users':
        Expect(counts={'users': 10000}),
    'A SaaS with 10k users':
        Expect(counts={'users': 10000}),
    'A social media app with 10k users, posts, and viral content':
        Expect(counts={'users': 10000}),
    'A social media app with 5k users and influencer content':
        Expect(counts={'users': 5000}),
    'Indian social media platform with 5k users':
        Expect(counts={'users': 5000}),
    'Latin American social media app with 3k users':
        Expect(counts={'users': 3000}),
    'Social media app with 5k users':
        Expect(counts={'users': 5000}),
    'A Netflix-like streaming service with 10k subscribers and a content library':
        Expect(counts={'subscribers': 10000}),
    'A streaming service with 5k subscribers and a diverse content library':
        Expect(counts={'subscribers': 5000}),
    'Latin American streaming platform with Spanish content library':
        Expect(),
    'Asian streaming platform with drama and animation content':
        Expect(attributes={('content', 'genre'): {'animation', 'drama'}}),
    'Streaming platform with 10k subscribers':
        Expect(counts={'subscribers': 10000}),
    'A travel booking platform with 5k users, hotels, and international flights':
        Expect(counts={'users': 5000}),
    'Global travel platform with 3k users, hotels, and flights':
        Expect(counts={'users': 3000}),
    'Southeast Asian travel platform with flights to Bangkok and Bali':
        Expect(),
    'European travel agency with flights and hotels across EU cities':
        Expect(),
    'Travel platform with 5k users':
        Expect(counts={'users': 5000}),
    'SaaS startup: MRR $50k in Jan, Q3 slump, doubled by year end':
        Expect(directions=[('Q3', '<', 'Q2')]),
    'Ecommerce store with 10k customers: Black Friday spike, Christmas peak, Q1 slump':
        Expect(counts={'customers': 10000}, directions=[('Nov', '>', 'Oct'), ('Dec', '>', 'Oct'), ('Q1', '<', 'Q2')]),
    'A tech company with 1000 employees, monthly payroll, and 4 departments':
        Expect(counts={'employees': 1000, 'departments': 4}),
    'A gaming platform with 10k players, matches, and leaderboards':
        Expect(counts={'players': 10000}),
    'A CRM with 500 companies, contacts, deals pipeline, and activities':
        Expect(counts={'companies': 500}),
    'An insurance company with 2k customers, policies, and claims':
        Expect(counts={'customers': 2000}),
    'an insurance company with 2k claims':
        Expect(counts={'claims': 2000}),
    'SaaS company with 5k users: MRR from $50k in Jan, doubled by December':
        Expect(counts={'users': 5000}),
    'A hospital with 500 patients and doctors.':
        Expect(counts={'patients': 500}),
    'An ecommerce store with 1000 customers and orders.':
        Expect(counts={'customers': 1000}),
    'A fintech startup with 10k customers, 3% fraud rate, and IBAN accounts':
        Expect(counts={'customers': 10000}, rates={('transactions', 'is_fraud'): 0.03}),
    'A platform with subscription transactions and crypto wallets':
        Expect(),
    'A fintech platform with subscription transactions and crypto wallets':
        Expect(),
    'SaaS company: MRR from $50k in January to $200k in December':
        Expect(),
    'SaaS mrr $50k in Jan, $90k in June, $200k in December':
        Expect(),
    'SaaS mrr $50k in Jan, peak in November, $200k in Dec':
        Expect(directions=[('Nov', '>', 'Oct')]),
    'Ecommerce orders: Q4 spike, Q1 slump':
        Expect(directions=[('Q4', '>', 'Q3'), ('Q1', '<', 'Q2')]),
    'SaaS revenue: strong Q4, flat Q2':
        Expect(directions=[('Q4', '>', 'Q3')]),
    'SaaS mrr: $100k in Q1, $150k in Q2, $200k in Q3, $250k in Q4':
        Expect(),
    'Ecommerce orders: Black Friday spike, Christmas peak':
        Expect(directions=[('Nov', '>', 'Oct'), ('Dec', '>', 'Oct')]),
    'Ecommerce orders: back to school surge':
        Expect(directions=[('Aug', '>', 'Jul')]),
    'SaaS signups: New Year spike, summer slump':
        Expect(directions=[('Jan', '>', 'Feb'), ('Jul+Aug', '<', 'May+Jun')]),
    'SaaS startup: MRR 10x growth over the year':
        Expect(),
    'Fintech transaction volume doubled over the year':
        Expect(),
    'Ecommerce GMV tripled in one year':
        Expect(),
    'SaaS mrr $50k in January, doubled by December':
        Expect(),
    'SaaS revenue halved after the pivot':
        Expect(),
    'SaaS mrr: dip in March, peak in November':
        Expect(directions=[('Mar', '<', 'Feb'), ('Nov', '>', 'Oct')]),
    'Ecommerce orders: slump in January, boom in December':
        Expect(directions=[('Jan', '<', 'Feb'), ('Dec', '>', 'Nov')]),
    'A marketplace':
        Expect(),
    'An ecommerce store with 2k customers':
        Expect(counts={'customers': 2000}),
    'A SaaS company with 1k users':
        Expect(counts={'users': 1000}),
    'An ecommerce store with customers, products, and orders':
        Expect(),
    'A SaaS company':
        Expect(),
    'A large retail company with 50000 customers, 5000 products, and 1M orders.':
        Expect(counts={'customers': 50000, 'products': 5000, 'orders': 1000000}),
    'SaaS company: MRR from $50k in Jan to $100k in Dec, Q3 slump':
        Expect(directions=[('Q3', '<', 'Q2')]),
    'Ecommerce orders: Black Friday spike, Christmas peak, Q1 slump':
        Expect(directions=[('Nov', '>', 'Oct'), ('Dec', '>', 'Oct'), ('Q1', '<', 'Q2')]),
    'Fintech transactions: strong Q4, flat Q2, dip in March':
        Expect(directions=[('Q4', '>', 'Q3'), ('Mar', '<', 'Feb')]),
    'Ecommerce store with 5k orders: revenue from $80k in Jan to $120k in Oct, Black Friday spike, Christmas peak':
        Expect(counts={'orders': 5000}, directions=[('Nov', '>', 'Oct'), ('Dec', '>', 'Oct')]),
    'Fintech GMV doubled over the year':
        Expect(),
    'Ecommerce sales tripled in one year':
        Expect(),
    'SaaS mrr $20k in January, 5x growth':
        Expect(),
    'SaaS company with 5k users: MRR from $50k in January, doubled by December, Q3 slump, Black Friday spike':
        Expect(counts={'users': 5000}, directions=[('Q3', '<', 'Q2'), ('Nov', '>', 'Oct')]),
    'SaaS startup with 2k users: MRR $5k in January, 10x growth over the year':
        Expect(counts={'users': 2000}),
    'Ecommerce store with 10k customers: revenue from $200k in Jan to $350k in Sep, Black Friday spike, Christmas peak':
        Expect(counts={'customers': 10000}, directions=[('Nov', '>', 'Oct'), ('Dec', '>', 'Oct')]),
    'Fintech with 5k customers: transaction volume strong Q4, tax season bump in April, Q1 slow start':
        Expect(counts={'customers': 5000}, directions=[('Q4', '>', 'Q3'), ('Apr', '>', 'May'), ('Q1', '<', 'Q3')]),
    'B2B SaaS platform with 1k customers: ARR $500k in Jan, doubled by December, summer slump':
        Expect(counts={'users': 1000}, directions=[('Jul+Aug', '<', 'May+Jun')]),
    'An ecommerce store with 10k orders: revenue from $10k in January to $120k in December, with a Black Friday spike and a dip in August':
        Expect(counts={'orders': 10000}, directions=[('Nov', '>', 'Oct'), ('Aug', '<', 'Jul')]),
    'A fintech company with 2000 customers.':
        Expect(counts={'customers': 2000}),
    'A fintech company':
        Expect(),
    'An ecommerce store':
        Expect(),
    'A SaaS company with 5k users, monthly subscriptions, and 20% churn':
        Expect(counts={'users': 5000}, rates={('users', 'churned'): 0.2}, attributes={('subscriptions', 'billing_cycle'): {'monthly'}}),
    'German SaaS company in Berlin with 2k customers':
        Expect(counts={'users': 2000}),
    'Brazilian fintech with R$ transactions and CPF verification':
        Expect(),
    'Indian startup in Bangalore with ₹ salary bands and Aadhaar KYC':
        Expect(),
    'Japanese ecommerce store with 10k orders':
        Expect(counts={'orders': 10000}),
    'Ecommerce store':
        Expect(),
    'A SaaS company with 800 customers and 1200 subscriptions':
        Expect(counts={'users': 800, 'subscriptions': 1200}),
    'A fintech with 500 customers and 20000 transactions and a 1.5% fraud rate':
        Expect(counts={'customers': 500, 'transactions': 20000}, rates={('transactions', 'is_fraud'): 0.015}),
    'A SaaS company with 5000 users and monthly subscriptions.':
        Expect(counts={'users': 5000}, attributes={('subscriptions', 'billing_cycle'): {'monthly'}}),
    'A German fintech with 5k customers':
        Expect(counts={'customers': 5000}),
    'A Brazilian HR system with 200 employees':
        Expect(counts={'employees': 200}),
    'A UK healthcare provider with 1k patients':
        Expect(counts={'patients': 1000}),
    'A marketplace with 10k sellers':
        Expect(counts={'sellers': 10000}),
    'An ecommerce store with 2000 customers and 10000 orders':
        Expect(counts={'customers': 2000, 'orders': 10000}),
}
