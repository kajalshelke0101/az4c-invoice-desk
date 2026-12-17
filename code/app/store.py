"""Paused runs (on disk, so they survive a restart) and writes to mock_system/."""
import json, re, time
from pathlib import Path
from . import tools

CODE_DIR = Path(__file__).resolve().parent.parent
RUNS = CODE_DIR / "runs"
MOCK = CODE_DIR.parent / "mock_system"


def _path(run_id):
    if not re.fullmatch(r"tr-[0-9a-f]{12}", run_id):
        raise ValueError(f"bad run id: {run_id}")
    return RUNS / f"{run_id}.json"


def save(state):
    RUNS.mkdir(exist_ok=True)
    path = _path(state["result"]["trace_id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load(run_id):
    return json.loads(_path(run_id).read_text(encoding="utf-8"))


def pending():
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(RUNS.glob("tr-*.json"))]
    return [r for r in runs if r["status"] == "pending"]


def _vendor_email(invoice_id, result):
    inv = tools.get_invoice(invoice_id)
    rows = []
    for f in result["findings"]:
        where = f.get("line_id", "Invoice GST total")
        if f["code"] == "MISSING_GRN":
            rows.append("- We have no goods receipt for this order. Please send proof of delivery.")
        else:
            ask = {"QTY_SHORT": "a credit note or proof of delivery",
                   "PRICE_VARIANCE": "a credit note or a corrected invoice",
                   "GST_MISMATCH": "a corrected invoice"}.get(f["code"])
            if ask:
                rows.append(f"- {where}: we expected {f['expected']}, you invoiced {f['invoiced']}. Please send {ask}.")
    return (f"Subject: Invoice {inv['vendor_invoice_no']} is on hold\n\nDear Accounts Team,\n\n"
            f"We have put your invoice {inv['vendor_invoice_no']} (order {inv['po_id']}) on hold:\n\n"
            + "\n".join(rows) + "\n\nRegards,\nAccounts Payable, Kestrel Auto Components\n")


def record(invoice_id, result, approved_by):
    """Write the final decision. Call only after approval (or when none is needed)."""
    MOCK.mkdir(exist_ok=True)
    line = {"invoice_id": invoice_id, "status": result["decision"], "reason": result["reason_code"],
            "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "run_id": result["trace_id"], "approved_by": approved_by}
    with (MOCK / "erp_payment_status.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    if result["decision"] == "hold":
        (MOCK / "outbox").mkdir(exist_ok=True)
        (MOCK / "outbox" / f"{invoice_id}.md").write_text(_vendor_email(invoice_id, result), encoding="utf-8")


def resolve(run_id, action, decision=None, reason_code=None):
    state = load(run_id)
    if state["status"] != "pending":
        raise ValueError(f"run {run_id} is already {state['status']}")
    result = state["result"]
    if action == "change":
        if not decision:
            raise ValueError("change needs --decision pay|hold|escalate (and optionally --reason-code)")
        result["decision"] = decision
        result["reason_code"] = reason_code or result["reason_code"]
    if action != "reject":
        record(state["invoice_id"], result, "ap_manager")
    state["status"] = {"approve": "approved", "change": "changed", "reject": "rejected"}[action]
    save(state)
    return state["status"]
