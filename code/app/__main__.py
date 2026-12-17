"""Entry point for your system. Run these from the code/ folder:

    python -m app run --case ../samples/UC1-S01.json --out out/UC1-S01.json
    python -m app run --case <case.json> --out <result.json> --auto-approve
    python -m app approve <run_id> --action approve|reject|change
    python -m app eval --cases tests/cases

Keep the command names and options. Everything behind them is yours to build,
in this package or in modules it imports.

eval writes tests/score.json when it runs tests/cases, in this format:
    {"cases": 20, "score": 85.0, "per_case": [{"case_id": "...", "score": 1.0}]}
score is 0 to 100; each per_case score is 0 to 1.
"""
import argparse
import json
import os
import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent


def load_env_file(path: Path) -> None:
    """Load KEY=value lines from code/.env. Variables already set take priority."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


load_env_file(CODE_DIR / ".env")

from . import llm, orchestrator, store  # noqa: E402  (after .env is loaded)


def run_case(case: dict, auto_approve: bool) -> dict:
    """Run one case end to end and return its result (format: ../schema/result.schema.json)."""
    invoice_id = case["input"]["invoice_id"]
    outcome = orchestrator.investigate(invoice_id)
    result = {"case_id": case["case_id"], **outcome}
    if result["amount"] is None:          # no such invoice: nothing to record
        return result
    if not result["needs_human"]:
        store.record(invoice_id, result, "not required")
    elif auto_approve:
        store.record(invoice_id, result, "auto-approve")
    else:
        store.save({"status": "pending", "invoice_id": invoice_id, "result": result})
        print(f"Waiting for approval: python -m app approve {result['trace_id']} --action approve")
    return result


def approve(run_id: str, action: str, decision=None, reason_code=None) -> None:
    """Resume a paused run with the person's decision."""
    print(f"{run_id}: {store.resolve(run_id, action, decision, reason_code)}")


def score_case(result: dict, expected: dict) -> float:
    """Fraction of the scored fields that are right, from 0 to 1."""
    amount = expected.get("amount")
    checks = [
        result["decision"] == expected["decision"],
        result["reason_code"] in expected["reason_code"],
        result["needs_human"] == expected["needs_human"],
        set(expected.get("must_cite", [])) <= set(result["citations"]),
        amount is None or (result["amount"] is not None
                           and abs(result["amount"] - amount["value"]) <= amount["tolerance"]),
    ]
    return round(sum(checks) / len(checks), 2)


def cmd_run(args) -> None:
    case = json.loads(Path(args.case).read_text(encoding="utf-8"))
    result = run_case(case, args.auto_approve)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")


def cmd_eval(args) -> None:
    cases_dir = Path(args.cases).resolve()
    expected_dir = cases_dir / "expected"
    if not expected_dir.is_dir():
        expected_dir = cases_dir.parent / "expected"
    per_case, degraded = [], 0
    for case_file in sorted(cases_dir.glob("*.json")):
        case = json.loads(case_file.read_text(encoding="utf-8"))
        expected = json.loads((expected_dir / case_file.name).read_text(encoding="utf-8"))
        try:
            result = run_case(case, auto_approve=True)
            out = CODE_DIR / "out" / case_file.name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
            score = score_case(result, expected)
            degraded += bool(result.get("degraded"))
        except Exception as e:
            print(f"{case['case_id']}: {type(e).__name__}: {e}", file=sys.stderr)
            score = 0.0
        per_case.append({"case_id": case["case_id"], "score": score})
        print(f"{case['case_id']}  {score:.2f}")
    total = round(100 * sum(c["score"] for c in per_case) / len(per_case), 1) if per_case else 0.0
    print(f"Score: {total}% over {len(per_case)} cases")
    if degraded:
        print(f"WARNING: {degraded} case(s) ran without a verified model answer. Check keys and limits.")
    if cases_dir.is_relative_to(CODE_DIR / "tests"):
        report = {"cases": len(per_case), "score": total, "degraded_runs": degraded,
                  "models": {r: llm.model_for(r) for r in ("orchestrator", "specialist")}, "per_case": per_case}
        (CODE_DIR / "tests" / "score.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def cmd_approve(args) -> None:
    approve(args.run_id, args.action, args.decision, args.reason_code)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app", description="UC1: Invoice exception desk")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="run one case end to end and write the result")
    p.add_argument("--case", required=True, help="case JSON file")
    p.add_argument("--out", required=True, help="where to write the result JSON")
    p.add_argument("--auto-approve", action="store_true", help="approve at the approval step without waiting")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("eval", help="run every case in a folder and print the score")
    p.add_argument("--cases", required=True, help="folder of case JSON files")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("approve", help="resume a paused run")
    p.add_argument("run_id")
    p.add_argument("--action", required=True, choices=["approve", "reject", "change"])
    p.add_argument("--decision", choices=["pay", "hold", "escalate"])
    p.add_argument("--reason-code", choices=["CLEAN_MATCH", *orchestrator.PRECEDENCE])
    p.set_defaults(func=cmd_approve)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
