```mermaid
flowchart TD
  C[Case: invoice_id] --> O[Orchestrator: plan]
  O --> Q[quantity_agent] & P[price_agent] & T[tax_agent] & D[duplicate_agent] & V[vendor_risk_agent] & M[correspondence_agent]
  Q & P & T & D & V & M --> R{Cross-check reports}
  R -- disagree, max 2 --> O
  R --> X[Policy precedence AP-POL 7.1]
  X --> H{Needs a person?}
  H -- yes --> A[Approve / reject / change]
  H -- no --> S[(mock_system)]
  A -- approve or change --> S
  Q & P & T & D & V & M -. tools only .-> DB[(ap.sqlite + docs)]
```
