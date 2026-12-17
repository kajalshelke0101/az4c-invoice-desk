"""Local approval screen: python -m app.web  then open http://127.0.0.1:8000"""
import html, json, secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs
from . import store

TOKEN = secrets.token_hex(16)     # stops other web pages from posting approvals


def page():
    cards = ""
    for run in store.pending():
        r, e = run["result"], html.escape
        why = "".join(f"<li><b>{e(a)}</b>: {e(s)}</li>" for a, s in r["reports"].items())
        cards += f"""<section><h2>{e(run['invoice_id'])}: {e(r['decision'].upper())} ({e(r['reason_code'])})</h2>
<p>Amount ₹{r['amount'] or 0:,.2f}. Specialists chosen: {e(', '.join(r['plan']))}</p><ul>{why}</ul>
<details><summary>Findings and citations</summary><pre>{e(json.dumps(r['findings'], indent=2))}
{e(', '.join(r['citations']))}</pre></details>
<form method="post"><input type="hidden" name="token" value="{TOKEN}">
<input type="hidden" name="run_id" value="{e(r['trace_id'])}">
<button name="action" value="approve">Approve</button> <button name="action" value="reject">Reject</button>
</form></section>"""
    return ("<!doctype html><meta charset=utf-8><title>AP approvals</title><style>body{font-family:sans-serif;"
            "max-width:760px;margin:2em auto;padding:0 1em}section{border:1px solid #ccc;border-radius:8px;"
            "padding:1em;margin:1em 0}pre{overflow:auto}</style><h1>Invoices waiting for approval</h1>"
            + (cards or "<p>Nothing is waiting.</p>"))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page().encode())

    def do_POST(self):
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        if form.get("token") != TOKEN or form.get("action") not in ("approve", "reject"):
            return self.send_error(403)
        store.resolve(form["run_id"], form["action"])
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()


if __name__ == "__main__":
    print("Approval screen: http://127.0.0.1:8000")
    HTTPServer(("127.0.0.1", 8000), Handler).serve_forever()
