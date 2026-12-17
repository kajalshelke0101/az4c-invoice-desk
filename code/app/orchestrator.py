"""Plans which specialists to run, reviews their work (two send-backs at most), applies the policy."""
import json, uuid
from concurrent.futures import ThreadPoolExecutor
from . import llm, tools
from .agents import SPECIALISTS, run_specialist

PRECEDENCE = ["DUPLICATE", "VENDOR_BLOCKED", "BANK_CHANGE_RISK", "UNKNOWN_PO", "MISSING_GRN",
              "QTY_SHORT", "PRICE_VARIANCE", "GST_MISMATCH"]          # AP-POL 7.1
ESCALATE = {"DUPLICATE", "VENDOR_BLOCKED", "BANK_CHANGE_RISK", "UNKNOWN_PO"}


def required_agents(s):
    """The minimum the policy needs for these signals. The planner may add more, never fewer."""
    need = {"tax_agent", "quantity_agent"}
    if s["po_found"] and s["any_unit_price_differs_from_po"]:
        need.add("price_agent")
    if s["same_vendor_same_total_invoices"] or s["already_paid"]:
        need.add("duplicate_agent")
    days = s["bank_changed_days_before_invoice"]
    if s["vendor_status"] != "active" or (days is not None and 0 <= days <= 30 and s["total_over_5_lakh"]):
        need.add("vendor_risk_agent")
    if s["vendor_email_present"]:
        need.add("correspondence_agent")
    return need


def plan(signals, trace_id):
    catalogue = "\n".join(f"- {n}: {job}" for n, (_, job) in SPECIALISTS.items())
    messages = [
        {"role": "system", "content": "You lead an accounts payable team. Pick only the specialists this invoice "
         "needs, from the signals.\n" + catalogue + "\nRules: tax and quantity checks always apply. Price check "
         "when a unit price differs from the PO. Duplicate check when another invoice has the same total or it is "
         "already paid. Vendor risk when the vendor is not active, or the bank changed 0-30 days before an "
         "invoice over 5 lakh. Correspondence when there is a vendor email.\n"
         'Reply with JSON only: {"agents": [...], "reason": "..."}'},
        {"role": "user", "content": json.dumps(signals)},
    ]
    need, chosen, reason = required_agents(signals), set(), ""
    try:
        for _ in range(3):
            msg = llm.chat("orchestrator", messages, trace_id, "orchestrator")
            try:
                answer = llm.parse_json(msg.get("content"))
                chosen = set(answer["agents"]) & set(SPECIALISTS)
                reason = str(answer.get("reason", ""))
                if not need - chosen:
                    return sorted(chosen), reason, False
                problem = f"missing required specialists: {sorted(need - chosen)}"
            except (ValueError, KeyError, TypeError) as e:
                problem = f"invalid plan: {e}"
            llm.log(trace_id, {"agent": "orchestrator", "rejected_plan": problem})
            messages += [msg, {"role": "user", "content": problem + ". Reply again with JSON only."}]
    except llm.LLMError as e:
        reason = f"planner unavailable: {e}"
        return sorted(need), reason, True
    return sorted(need | chosen), reason + " (completed by policy guardrail)", False


def _run_parallel(names, invoice_id, trace_id, feedback=None):
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = pool.map(lambda n: run_specialist(n, invoice_id, trace_id, (feedback or {}).get(n)), names)
        return {r["agent"]: r for r in results}


def disagreements(reports, signals):
    """Cross-check the reports against each other and the signals. {agent: what to redo}."""
    codes = {f["code"] for r in reports.values() for f in (r["facts"] or {}).get("findings", [])}
    redo = {}
    for name in required_agents(signals) - set(reports):
        redo[name] = "this check is required but has not run"
    for name, r in reports.items():
        if not r["verified"]:
            redo[name] = "your earlier report could not be verified; call the tool and report it exactly"
    # The quantity and price agents must agree on whether the PO exists.
    have = [n for n in ("quantity_agent", "price_agent") if n in reports and reports[n]["facts"]]
    unknown = {any(f["code"] == "UNKNOWN_PO" for f in reports[n]["facts"]["findings"]) for n in have}
    if len(unknown) > 1 or ("UNKNOWN_PO" in codes) == signals["po_found"]:
        redo.update({n: "reports disagree on whether the PO exists; check again" for n in have})
    return redo


def investigate(invoice_id):
    trace_id = "tr-" + uuid.uuid4().hex[:12]
    inv = tools.get_invoice(invoice_id)
    if not inv:
        return {"trace_id": trace_id, "decision": "escalate", "reason_code": "UNKNOWN_PO", "amount": None,
                "citations": [], "other_reasons": [], "needs_human": True, "findings": [],
                "plan": [], "plan_reason": "invoice not found", "degraded": True, "reports": {}}
    signals = tools.signals(invoice_id)
    agents, why, planner_down = plan(signals, trace_id)
    llm.log(trace_id, {"agent": "orchestrator", "signals": signals, "plan": agents, "reason": why})
    reports = _run_parallel(agents, invoice_id, trace_id)
    rounds = 0
    while rounds < 2 and (redo := disagreements(reports, signals)):
        rounds += 1
        llm.log(trace_id, {"agent": "orchestrator", "send_back": rounds, "redo": redo})
        reports.update(_run_parallel(sorted(redo), invoice_id, trace_id, redo))

    findings = [f for r in reports.values() if r["facts"] for f in r["facts"].get("findings", [])]
    codes = sorted({f["code"] for f in findings}, key=PRECEDENCE.index)
    incomplete = sorted(n for n, r in reports.items() if r["facts"] is None)
    degraded = planner_down or any(not r["verified"] for r in reports.values())
    main = codes[0] if codes else "CLEAN_MATCH"
    decision = "pay" if not codes else "escalate" if main in ESCALATE else "hold"
    if incomplete and decision == "pay":
        decision = "escalate"          # never release money on a check that did not run

    cites = [invoice_id] + [l["line_id"] for l in inv["lines"]]
    for r in reports.values():
        cites += (r["facts"] or {}).get("citations", [])
    for f in findings:
        cites += f["citations"]
    if not codes:
        cites.append("AP-POL-3.1")
    return {"trace_id": trace_id, "decision": decision, "reason_code": main, "other_reasons": codes[1:],
            "amount": inv["total"], "citations": list(dict.fromkeys(cites)),
            "needs_human": decision != "pay" or inv["total"] > 500000 or degraded,   # AP-POL 8
            "findings": findings, "plan": agents, "plan_reason": why, "send_back_rounds": rounds,
            "degraded": degraded, "incomplete_checks": incomplete,
            "reports": {n: r["summary"] for n, r in reports.items()}}
