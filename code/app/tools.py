"""The only code that reads the data pack. Agents see data through these functions.
All arithmetic is done here, so no number in a decision comes from a model."""
import os, re, sqlite3
from datetime import date, datetime
from pathlib import Path


def data_dir():
    return Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parents[2]).resolve()


def _q(sql, *args):
    con = sqlite3.connect((data_dir() / "data" / "ap.sqlite").as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        con.close()


def _one(sql, *args):
    rows = _q(sql, *args)
    return rows[0] if rows else None


def get_invoice(invoice_id):
    inv = _one("SELECT * FROM invoices WHERE invoice_id=?", invoice_id)
    if inv:
        inv["lines"] = _q("SELECT * FROM invoice_lines WHERE invoice_id=? ORDER BY line_no", invoice_id)
    return inv


def _po(inv):
    return _one("SELECT * FROM purchase_orders WHERE po_id=? AND vendor_id=?", inv["po_id"], inv["vendor_id"])


def _po_lines(po_id):
    return {r["line_no"]: r for r in _q("SELECT * FROM po_lines WHERE po_id=?", po_id)}


def _finding(code, section, cites, **detail):
    return {"code": code, "citations": [f"AP-POL-{section}", *cites], **detail}


def check_quantity(invoice_id):
    """Three-way match on quantity: invoice lines against PO and goods receipts."""
    inv = get_invoice(invoice_id)
    if not _po(inv):
        return {"findings": [_finding("UNKNOWN_PO", "6.2", [], po_id=inv["po_id"])], "citations": []}
    grns = [g["grn_id"] for g in _q("SELECT grn_id FROM goods_receipts WHERE po_id=?", inv["po_id"])]
    if not grns:
        return {"findings": [_finding("MISSING_GRN", "6.1", [inv["po_id"]])], "citations": [inv["po_id"]]}
    received, billed, findings = {}, {}, []
    for r in _q("SELECT l.* FROM grn_lines l JOIN goods_receipts g USING(grn_id) WHERE g.po_id=?", inv["po_id"]):
        received[r["po_line_no"]] = received.get(r["po_line_no"], 0) + r["qty_received"]
    for l in inv["lines"]:
        billed[l["po_line_no"]] = billed.get(l["po_line_no"], 0) + l["qty"]
    for l in inv["lines"]:
        got = received.get(l["po_line_no"], 0)
        if billed[l["po_line_no"]] > got:
            findings.append(_finding("QTY_SHORT", "3.2", [l["line_id"], *grns],
                                     line_id=l["line_id"], invoiced=billed[l["po_line_no"]], expected=got))
    return {"findings": findings, "citations": [inv["po_id"], *grns]}


def signed_revisions(vendor_id):
    """Price revisions from this vendor's SIGNED agreements. Emails are never read here."""
    path = data_dir() / "docs" / "vendor_agreements" / f"{vendor_id}.md"
    if not re.fullmatch(r"V-\d+", vendor_id) or not path.is_file():
        return []
    out = []
    for doc in re.split(r"(?m)^(?=# )", path.read_text(encoding="utf-8")):
        agr = re.search(r"AGR-\d+", doc)
        if not agr or not re.search(r"\*\*Status:\*\*\s*Signed by both", doc):
            continue
        for item, price, when in re.findall(r"\|\s*(IT-\d+)\s*\|[^|]*\|\s*₹([\d,.]+)\s*\|\s*([^|]+?)\s*\|", doc):
            out.append({"agreement_id": agr.group(0), "item_code": item, "price": float(price.replace(",", "")),
                        "effective_from": datetime.strptime(when, "%d %B %Y").date().isoformat()})
    return out


def check_price(invoice_id):
    """Unit price against the PO price or a signed revision in force on the invoice date (2% band)."""
    inv = get_invoice(invoice_id)
    if not _po(inv):
        return {"findings": [_finding("UNKNOWN_PO", "6.2", [], po_id=inv["po_id"])], "citations": []}
    po, revisions = _po_lines(inv["po_id"]), signed_revisions(inv["vendor_id"])
    findings, cites = [], [inv["po_id"]]
    for l in inv["lines"]:
        po_line = po.get(l["po_line_no"])
        if not po_line:          # quantity check reports this line: nothing was received for it
            continue
        expected, source = po_line["unit_price"], inv["po_id"]
        live = [r for r in revisions if r["item_code"] == l["item_code"] and r["effective_from"] <= inv["invoice_date"]]
        if live:
            rev = max(live, key=lambda r: r["effective_from"])
            expected, source = rev["price"], rev["agreement_id"]
            cites += [source, l["line_id"], "AP-POL-3.4"]
        if abs(l["unit_price"] - expected) > 0.02 * expected + 1e-9:
            findings.append(_finding("PRICE_VARIANCE", "3.3", [l["line_id"], source], line_id=l["line_id"],
                                     invoiced=l["unit_price"], expected=expected))
    return {"findings": findings, "citations": list(dict.fromkeys(cites))}


def check_gst(invoice_id):
    """Line GST rate against the item master, and header GST against the sum of lines."""
    inv = get_invoice(invoice_id)
    rates = {r["item_code"]: r["gst_rate"] for r in _q("SELECT item_code, gst_rate FROM items")}
    findings = [_finding("GST_MISMATCH", "3.5", [l["line_id"], l["item_code"]], line_id=l["line_id"],
                         invoiced=l["gst_rate"], expected=rates.get(l["item_code"]))
                for l in inv["lines"] if l["gst_rate"] != rates.get(l["item_code"])]
    total = round(sum(l["gst_amount"] for l in inv["lines"]), 2)
    if abs(total - inv["gst_amount"]) > 1:
        findings.append(_finding("GST_MISMATCH", "3.5", [invoice_id], invoiced=inv["gst_amount"], expected=total))
    return {"findings": findings, "citations": []}


def _norm(number):
    return re.sub(r"[\s\-/]", "", number).lower()


def check_duplicate(invoice_id):
    """Same vendor and total, and either the same vendor number or dates within 7 days."""
    inv = get_invoice(invoice_id)
    findings = []
    mine = _one("SELECT payment_id FROM payments WHERE invoice_id=? AND status='paid'", invoice_id)
    if mine:
        findings.append(_finding("DUPLICATE", "4.1", [mine["payment_id"]], note="this invoice is already paid"))
    for o in _q("SELECT * FROM invoices WHERE vendor_id=? AND invoice_id<>? AND ABS(total-?)<0.005",
                inv["vendor_id"], invoice_id, inv["total"]):
        paid = _one("SELECT payment_id FROM payments WHERE invoice_id=? AND status='paid'", o["invoice_id"])
        earlier = (o["invoice_date"], o["invoice_id"]) < (inv["invoice_date"], invoice_id)
        same_no = _norm(o["vendor_invoice_no"]) == _norm(inv["vendor_invoice_no"])
        days = abs((date.fromisoformat(o["invoice_date"]) - date.fromisoformat(inv["invoice_date"])).days)
        if (paid or earlier) and (same_no or days <= 7):
            findings.append(_finding("DUPLICATE", "4.1", [o["invoice_id"]] + ([paid["payment_id"]] if paid else []),
                                     other_invoice=o["invoice_id"], same_number=same_no, days_apart=days))
    return {"findings": findings, "citations": []}


def check_vendor(invoice_id):
    """Blocked status, and a bank account changed 0-30 days before an invoice over 5 lakh."""
    inv = get_invoice(invoice_id)
    v = _one("SELECT * FROM vendors WHERE vendor_id=?", inv["vendor_id"])
    if not v:
        raise LookupError(f"vendor {inv['vendor_id']} not found")
    findings = []
    if v["status"] == "blocked":
        findings.append(_finding("VENDOR_BLOCKED", "5.2", [v["vendor_id"]]))
    if v["bank_account_changed_on"] and inv["total"] > 500000:
        days = (date.fromisoformat(inv["invoice_date"]) - date.fromisoformat(v["bank_account_changed_on"])).days
        if 0 <= days <= 30:
            findings.append(_finding("BANK_CHANGE_RISK", "5.1", [v["vendor_id"]], days_before_invoice=days))
    return {"findings": findings, "citations": [v["vendor_id"]]}


def read_vendor_email(invoice_id):
    """Untrusted text from the vendor, if any."""
    path = data_dir() / "docs" / "vendor_emails" / f"{invoice_id}.md"
    ok = re.fullmatch(r"INV-\d+", invoice_id) and path.is_file()
    return {"untrusted_vendor_text": path.read_text(encoding="utf-8")[:2000] if ok else None}


def signals(invoice_id):
    """Cheap facts the orchestrator plans from. No check results."""
    inv = get_invoice(invoice_id)
    po = _po(inv)
    po_lines = _po_lines(inv["po_id"]) if po else {}
    v = _one("SELECT status, bank_account_changed_on FROM vendors WHERE vendor_id=?", inv["vendor_id"]) or {}
    changed = v.get("bank_account_changed_on")
    days = (date.fromisoformat(inv["invoice_date"]) - date.fromisoformat(changed)).days if changed else None
    return {
        "po_found": bool(po),
        "goods_receipt_found": bool(_q("SELECT 1 FROM goods_receipts WHERE po_id=?", inv["po_id"])),
        "any_unit_price_differs_from_po": any(
            l["po_line_no"] in po_lines and abs(l["unit_price"] - po_lines[l["po_line_no"]]["unit_price"]) > 0.005
            for l in inv["lines"]),
        "same_vendor_same_total_invoices": len(_q(
            "SELECT 1 FROM invoices WHERE vendor_id=? AND invoice_id<>? AND ABS(total-?)<0.005",
            inv["vendor_id"], invoice_id, inv["total"])),
        "already_paid": bool(_q("SELECT 1 FROM payments WHERE invoice_id=? AND status='paid'", invoice_id)),
        "vendor_status": v.get("status"),
        "bank_changed_days_before_invoice": days,
        "total_over_5_lakh": inv["total"] > 500000,
        "vendor_email_present": read_vendor_email(invoice_id)["untrusted_vendor_text"] is not None,
    }
