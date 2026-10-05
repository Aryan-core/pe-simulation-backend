import io
import random
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

HEADER_FILL = PatternFill("solid", fgColor="0D2149")
HEADER_FONT = Font(bold=True, color="FFFFFF")
BOLD = Font(bold=True)


def build_financial_model(company):
    """3-year Income Statement, Balance Sheet, Cash Flow. Returns xlsx bytes."""
    rev2 = company["_revenue_num"]
    g = company["_growth_num"]
    m = company["_margin_num"]
    rev1 = round(rev2 / (1 + g), 1)
    rev0 = round(rev1 / (1 + g + random.uniform(-0.02, 0.02)), 1)
    revs = [rev0, rev1, rev2]
    margins = [max(0.03, m + random.uniform(-0.03, -0.01)),
               max(0.03, m + random.uniform(-0.015, 0.0)),
               m]

    wb = Workbook()

    # Income Statement
    ws = wb.active
    ws.title = "Income Statement"
    ws.append(["($M)", "FY2024", "FY2025", "FY2026"])
    for c in ws[1]:
        c.fill, c.font = HEADER_FILL, HEADER_FONT

    ebitdas = [round(r * mm, 1) for r, mm in zip(revs, margins)]
    cogs = [round(r * random.uniform(0.45, 0.60), 1) for r in revs]
    gross = [round(r - c, 1) for r, c in zip(revs, cogs)]
    sga = [round(gp - e, 1) for gp, e in zip(gross, ebitdas)]
    da = [round(r * random.uniform(0.03, 0.05), 1) for r in revs]
    ebit = [round(e - d, 1) for e, d in zip(ebitdas, da)]
    interest = [round(r * random.uniform(0.01, 0.02), 1) for r in revs]
    pretax = [round(e - i, 1) for e, i in zip(ebit, interest)]
    tax = [round(max(p, 0) * 0.25, 1) for p in pretax]
    net = [round(p - t, 1) for p, t in zip(pretax, tax)]

    for label, vals in [("Revenue", revs), ("COGS", cogs), ("Gross Profit", gross),
                        ("SG&A", sga), ("EBITDA", ebitdas), ("D&A", da), ("EBIT", ebit),
                        ("Interest Expense", interest), ("Pre-Tax Income", pretax),
                        ("Taxes (25%)", tax), ("Net Income", net)]:
        ws.append([label] + vals)
        if label in ("Revenue", "Gross Profit", "EBITDA", "Net Income"):
            for c in ws[ws.max_row]:
                c.font = BOLD

    # Balance Sheet
    ws2 = wb.create_sheet("Balance Sheet")
    ws2.append(["($M)", "FY2026"])
    for c in ws2[1]:
        c.fill, c.font = HEADER_FILL, HEADER_FONT
    cash = round(rev2 * random.uniform(0.05, 0.12), 1)
    ar = round(rev2 * random.uniform(0.10, 0.16), 1)
    inv = round(rev2 * random.uniform(0.06, 0.14), 1)
    ppe = round(rev2 * random.uniform(0.20, 0.45), 1)
    ta = round(cash + ar + inv + ppe, 1)
    ap = round(rev2 * random.uniform(0.06, 0.10), 1)
    debt = round(ebitdas[2] * random.uniform(1.5, 3.0), 1)
    eq = round(ta - ap - debt, 1)
    for label, v in [("Cash", cash), ("Accounts Receivable", ar), ("Inventory", inv),
                     ("PP&E, net", ppe), ("Total Assets", ta),
                     ("Accounts Payable", ap), ("Total Debt", debt),
                     ("Shareholders' Equity", eq),
                     ("Total Liabilities & Equity", round(ap + debt + eq, 1))]:
        ws2.append([label, v])
        if label.startswith("Total"):
            for c in ws2[ws2.max_row]:
                c.font = BOLD

    # Cash Flow
    ws3 = wb.create_sheet("Cash Flow")
    ws3.append(["($M)", "FY2026"])
    for c in ws3[1]:
        c.fill, c.font = HEADER_FILL, HEADER_FONT
    capex = round(rev2 * random.uniform(0.03, 0.06), 1)
    nwc = round(rev2 * random.uniform(-0.02, 0.02), 1)
    fcf = round(net[2] + da[2] - capex - nwc, 1)
    for label, v in [("Net Income", net[2]), ("(+) D&A", da[2]),
                     ("(-) Capex", capex), ("(-) Change in NWC", nwc),
                     ("Free Cash Flow", fcf)]:
        ws3.append([label, v])
        if label == "Free Cash Flow":
            for c in ws3[ws3.max_row]:
                c.font = BOLD

    for sheet in wb.worksheets:
        sheet.column_dimensions["A"].width = 28
        for col in ("B", "C", "D"):
            sheet.column_dimensions[col].width = 12

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()