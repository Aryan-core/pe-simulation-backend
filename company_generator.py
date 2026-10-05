import random

SECTORS = {
    "HEALTHCARE": {
        "rev": (20, 150), "margin": (0.15, 0.40),
        "prefixes": ["Med", "Care", "Bio", "Vital", "Clin", "Nova", "Apex", "Meridian"],
        "suffixes": ["Core Systems", "Path Analytics", "Rx Solutions", "Bridge Health", "Point Medical", "Line Diagnostics", "Care Partners", "Genix Labs"],
        "niches": ["specialty diagnostics services", "outpatient care management software", "medical device components", "clinical trial support services", "home health coordination platforms"],
    },
    "TECH / IT": {
        "rev": (15, 60), "margin": (0.30, 0.75),
        "prefixes": ["Cyber", "Data", "Cloud", "Net", "Quant", "Signal", "Vertex", "Ion"],
        "suffixes": ["Shield Inc.", "Stack Systems", "Grid Technologies", "Works Software", "Layer Solutions", "Forge Labs", "Path Security", "Core Networks"],
        "niches": ["managed cybersecurity services", "workflow automation software", "cloud infrastructure monitoring", "enterprise data integration tools", "identity management platforms"],
    },
    "MANUFACTURING": {
        "rev": (18, 45), "margin": (0.14, 0.28),
        "prefixes": ["Precision", "MidWest", "Alpha", "Iron", "Summit", "Keystone", "Great Lakes", "Titan"],
        "suffixes": ["Parts Co.", "Steel Works", "Fabrication Group", "Components Inc.", "Industrial Corp.", "Machining LLC", "Casting Co.", "Tooling Group"],
        "niches": ["precision-machined components", "industrial fasteners and fittings", "custom metal fabrications", "specialty packaging equipment", "engineered plastic parts"],
    },
    "CONSUMER & RETAIL": {
        "rev": (40, 130), "margin": (0.09, 0.22),
        "prefixes": ["Fresh", "Urban", "Golden", "Harvest", "Coastal", "Prime", "Heritage", "Summit"],
        "suffixes": ["Foods Co.", "Brands Group", "Goods Inc.", "Market Holdings", "Provisions LLC", "Trading Co.", "Retail Group", "Life LLC"],
        "niches": ["premium beverage products", "better-for-you snack foods", "private-label household goods", "specialty pet products", "direct-to-consumer apparel"],
    },
    "PROF / BUSINESS SERVICES": {
        "rev": (18, 40), "margin": (0.24, 0.40),
        "prefixes": ["Strat", "Merit", "Beacon", "Clear", "Anchor", "Pinnacle", "Compass", "Cornerstone"],
        "suffixes": ["Edge Consulting", "Bridge Partners", "Point Advisory", "Path Group", "Line Services", "Stone Analytics", "Field Solutions", "Mark Advisors"],
        "niches": ["outsourced compliance services", "specialty staffing solutions", "financial process outsourcing", "supply chain advisory services", "insurance claims administration"],
    },
}

CUSTOMERS = ["mid-market enterprises", "regional hospital networks", "Fortune 1000 clients", "independent operators", "national retail chains", "government and institutional buyers"]
REGIONS = ["Mid-Atlantic", "Northeast", "Midwest", "Southeast", "Western US", "national footprint"]

PROFILES = {
    "operational": {"margin_mult": 1.00, "growth": (0.02, 0.07), "score": (60, 80)},
    "growth":      {"margin_mult": 0.90, "growth": (0.15, 0.35), "score": (65, 88)},
    "distressed":  {"margin_mult": 0.55, "growth": (-0.10, 0.02), "score": (35, 55)},
    "rollup":      {"margin_mult": 0.95, "growth": (0.05, 0.14), "score": (55, 78)},
}

HIGHLIGHT_POOL = [
    "Recurring revenue represents over {pct}% of total sales",
    "Long-tenured management team with average {yrs}+ years at the company",
    "Top 10 customers account for less than {pct}% of revenue",
    "EBITDA margins expanded in each of the last three fiscal years",
    "Proprietary processes create meaningful barriers to entry",
    "Underpenetrated adjacent markets offer a clear expansion path",
    "Asset-light model supports strong free cash flow conversion",
    "Diversified customer base with no concentration above {pct}% of revenue",
]

RISK_POOL = [
    "Dependence on key management personnel",
    "Customer concentration in top accounts",
    "Exposure to input cost inflation",
    "Competitive pressure from larger national players",
    "Working capital intensity during seasonal peaks",
    "Regulatory changes affecting core end markets",
    "Integration risk from recent acquisitions",
    "Legacy IT systems requiring modernization investment",
]

OPPORTUNITY = {
    "operational": "Opportunity to institutionalize operations, professionalize the finance function, and expand margins through procurement and pricing initiatives while maintaining the company's established position in {niche}.",
    "growth": "Strong tailwinds in {niche} support continued double-digit growth. Capital would fund sales expansion, geographic buildout, and product development to capture share ahead of competitors.",
    "distressed": "Underperformance relative to sector peers reflects fixable operational issues rather than structural decline. A turnaround plan targeting cost structure, working capital, and customer retention could restore margins to sector norms.",
    "rollup": "A highly fragmented market in {niche} presents a platform opportunity. The company's infrastructure and management systems can support add-on acquisitions at accretive multiples.",
}


def _fill(template):
    return (template
            .replace("{pct}", str(random.choice([15, 20, 25, 30, 40, 60, 70])))
            .replace("{yrs}", str(random.choice([8, 10, 12, 15]))))


def _make_name(sector, taken):
    s = SECTORS[sector]
    for _ in range(300):
        name = random.choice(s["prefixes"]) + " " + random.choice(s["suffixes"])
        if name not in taken:
            return name
    raise ValueError(f"Ran out of unique names for {sector} — expand prefixes/suffixes")


def generate_company(sector, profile, taken):
    s = SECTORS[sector]
    p = PROFILES[profile]

    revenue = round(random.uniform(*s["rev"]), 1)
    margin = max(0.04, round(random.uniform(*s["margin"]) * p["margin_mult"], 2))
    ebitda = round(revenue * margin, 1)
    growth = round(random.uniform(*p["growth"]), 3)
    score = random.randint(*p["score"])
    name = _make_name(sector, taken)
    niche = random.choice(s["niches"])

    description = (
        f"{name} is a provider of {niche} serving {random.choice(CUSTOMERS)} "
        f"across the {random.choice(REGIONS)}. The company generates approximately "
        f"${revenue}M in annual revenue with ${ebitda}M in EBITDA ({int(margin*100)}% margin), "
        f"with revenue {'growing' if growth >= 0 else 'declining'} at roughly "
        f"{abs(growth)*100:.0f}% annually over the recent period."
    )

    return {
        "name": name,
        "sector": sector,
        "revenue": f"${revenue}M",
        "ebitda": f"${ebitda}M",
        "margin": f"{int(margin*100)}%",
        "score": score,
        "description": description,
        "opportunity": OPPORTUNITY[profile].format(niche=niche),
        "highlights": [_fill(h) for h in random.sample(HIGHLIGHT_POOL, 4)],
        "risks": random.sample(RISK_POOL, 4),
        "_revenue_num": revenue,
        "_ebitda_num": ebitda,
        "_margin_num": margin,
        "_growth_num": growth,
    }


def generate_batch(sector, profile, count, existing_names):
    taken = set(existing_names)
    out = []
    for _ in range(count):
        c = generate_company(sector, profile, taken)
        taken.add(c["name"])
        out.append(c)
    return out