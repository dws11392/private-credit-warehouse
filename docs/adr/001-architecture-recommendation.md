# ADR 001 — Data Architecture Recommendation

**Status:** Proposed
**Date:** 2026-08-19
**Author:** Dominic W. Serra
**Decision:** Warehouse-first architecture with a raw object-storage landing tier

> *This is a written exercise. Meridian Credit Partners is a fictional firm, constructed
> to reflect the shape of a mid-market private credit manager. No real firm's data,
> systems, or internal information is described here.*

---

## Decision summary

Meridian should adopt a **cloud data warehouse as the single analytical source of truth,
fronted by a thin object-storage landing tier for raw, immutable source data.**

This is a hybrid, but a deliberately shallow one. Object storage serves as the landing and
archive layer only — it holds raw payloads and unstructured documents. It does not carry
its own compute engine, table format, or catalog. All modeling, transformation, and
serving happen in the warehouse.

I am explicitly **not** recommending a lakehouse. At Meridian's data volume and team size,
a lakehouse imports substantial operational complexity to solve problems the firm does not
have, and the complexity is paid in headcount the firm does not have either.

---

## Context

Meridian is a private credit manager originating asset-based loans to middle-market
borrowers, with capital from institutional and private investors. Roughly 400 active
facilities, a two-person operations team, and a five-person investment team.

**Current state.** Data lives in five places and is joined by hand:

| System | Access | Holds |
|---|---|---|
| Fund administration platform | Vendor portal, scheduled file exports | Positions, transactions, investor capital accounts |
| Loan servicing system | REST API | Facility terms, draws, repayments, borrowing base |
| CRM | REST API | Borrower relationships, pipeline, contacts |
| Project tracker | REST API | Operational workflow, diligence tasks |
| Spreadsheets | Shared drive | Everything the systems above don't do |

Reporting is assembled manually each month. A handful of no-code automations move data
between systems; they fail silently and nobody owns them. There is no reconciliation
between the servicing system and the fund administrator, so discrepancies are discovered
when someone notices a number looks wrong.

**What's driving the change.** Three things, in order of urgency:

1. **LP reporting risk.** Capital account statements are assembled from multiple sources by
   hand. An error reaches investors before it reaches anyone who would catch it.
2. **Scale.** Portfolio growth is outpacing the manual process. The operations team is the
   binding constraint on new originations, which is the wrong constraint for a credit firm.
3. **AI roadmap.** The firm intends to give LLM-based agents access to firm data. That
   requires structured, permissioned, documented data — and it will amplify whatever data
   quality exists rather than improve it.

---

## Requirements

**Functional**

- Single reconciled view of borrowers, facilities, positions, transactions, and investors
- Daily refresh; month-end and quarter-end are the load peaks
- Point-in-time history — what did we believe on the reporting date, not just what we
  believe now
- Automated reconciliation between servicing and fund administration
- Support for BI tooling and for direct SQL access by analysts
- Structured, governed exposure of data to AI agents, with output auditability

**Non-functional**

- Role-based access control by function, with full audit trail
- Lineage traceable end to end for compliance and error investigation
- Recoverable and replayable — a bad load must be correctable without re-requesting data
  from vendors
- Operable by one data engineer

**The binding constraint.** That last line is the one that decides this. Meridian is hiring
*a* data engineer, singular. Any architecture requiring a platform team to keep running is
not viable regardless of its technical merits. Architecture selection here is a staffing
decision wearing a technology costume.

**Volume.** Roughly 400 facilities, daily position snapshots, and transaction history
across a handful of years puts the analytical estate in the low tens of millions of rows —
single-digit gigabytes. This is a small-data problem. Every option below can handle the
volume comfortably, so volume is not a differentiator. Operability is.

---

## Options considered

### Option A — Warehouse only

Load all sources directly into a cloud data warehouse. No intermediate storage tier. ELT
inside the warehouse.

**For:** Simplest possible topology. One system to secure, monitor, and pay for. Fastest to
stand up. Entirely SQL-native, which matches the skills of the people who will use it.

**Against:** Three real problems. Raw payloads are only retained if the warehouse retains
them, so replay after a parsing error means re-requesting from vendors — and some vendor
APIs will not serve arbitrary history. There is no natural home for unstructured documents
(credit agreements, borrowing base certificates) that the AI roadmap will want. And
ingestion failures and load failures become the same failure, which makes them harder to
diagnose and recover from independently.

### Option B — Lakehouse

Object storage as the system of record with an open table format, a catalog, and a
distributed compute engine for transformation. Warehouse-style serving on the same storage.

**For:** Open formats avoid vendor lock-in at the storage layer. Handles structured and
unstructured data in one place. Scales far beyond anything Meridian will need. Strong story
for future machine learning workloads.

**Against:** The complexity is the point of failure. Table format maintenance, catalog
administration, compute cluster sizing and tuning, and a transformation layer written by
people comfortable with distributed processing. This is a platform, and platforms need
platform teams. At single-digit gigabytes, none of the scaling advantages are ever
realised — the firm would be paying the full operational cost of the architecture for none
of its benefit.

There is also a skills mismatch. Meridian's analysts write SQL. A lakehouse's natural
interface is a notebook, and the gap between "the data engineer can query it" and "the
investment team can query it" becomes a permanent bottleneck routed through one person.

### Option C — Warehouse-first with a raw object-storage landing tier *(recommended)*

Raw API responses and file exports land in object storage as immutable, date-partitioned
files. The warehouse reads from that tier via external stages and copy operations. All
modeling and serving happen in the warehouse. Object storage carries no compute engine,
no table format, and no catalog — it is a landing zone and an archive, nothing more.

**For:** Recovers what Option A lacks — replayability, a cheap independent archive, a home
for unstructured documents, and separation of ingestion failures from load failures — at
almost none of Option B's operational cost. The object tier is a bucket and a naming
convention. There is no cluster to size and no catalog to administer.

**Against:** One more system in the diagram, so one more thing to secure and monitor. A
marginally longer path from source to queryable data. Requires discipline about what the
object tier is *for* — the failure mode is letting it accrete transformation logic and
quietly become Option B by drift.

---

## Comparison

| | A: Warehouse only | B: Lakehouse | C: Warehouse + landing tier |
|---|---|---|---|
| Operable by one engineer | Yes | **No** | Yes |
| Fits SQL-native users | Yes | Partially | Yes |
| Replay after bad parse | **No** | Yes | Yes |
| Unstructured document home | **No** | Yes | Yes |
| Time to first value | Fastest | Slowest | Fast |
| Ongoing operational burden | Lowest | **Highest** | Low |
| Scales past 100x volume | Adequate | Yes | Adequate |
| Vendor lock-in at storage | Higher | Lowest | Low — raw data is portable |

---

## Recommendation and rationale

**Adopt Option C.**

The decisive argument is not technical capability, since all three options handle the
volume. It is that Option C is the only one that delivers replayability and a document
home while remaining operable by a single engineer.

**On replayability specifically.** Every warehouse project I have seen eventually
discovers that a field was parsed wrong months earlier. If the raw payload was retained,
that's a reprocessing job over the weekend. If it wasn't, it's an apologetic email to a
vendor asking for historical extracts they may not be able to produce — and for a firm
whose LP statements depend on the numbers, that difference matters more than any
performance characteristic.

**On the AI roadmap.** Agents querying firm data need three things: consistent structure,
enforced permissions, and documented meaning. All three are warehouse strengths and none
are lakehouse strengths. A lakehouse would require building a serving layer to provide what
the warehouse offers natively. Separately, the object tier gives credit agreements and
borrowing base certificates somewhere to live when document-based agent workflows arrive —
which they will, because that is where the manual effort in credit operations actually is.

**On lock-in.** The common objection to warehouse-first is vendor lock-in. Option C
substantially mitigates it: raw source data sits in open formats in object storage,
independent of the warehouse. What is locked in is the transformation layer — and if that
is written as version-controlled SQL rather than proprietary artifacts, migration is a
porting exercise rather than a re-derivation from vendors. That is an acceptable and
recoverable exposure.

**On cost.** At this volume, storage is negligible and compute dominates. The cost drivers
worth designing around are warehouse sizing, idle time between scheduled runs, and
transformation frequency — not data volume. Rather than forecast from assumptions, I would
establish the number from a proof of concept: run a representative daily load and
transformation cycle for two weeks, measure actual consumption, and extrapolate. A measured
figure survives scrutiny in a way an estimated one does not. What I can say now is that
under-sizing the warehouse and setting aggressive auto-suspend matters far more than any
architectural choice above.

---

## Consequences

**This makes easy:** SQL access for analysts without an intermediary. Straightforward RBAC
by function. Reprocessing without re-requesting from vendors. Point-in-time history through
warehouse-native snapshotting. Onboarding a second engineer, since the surface area is
small and conventional.

**This makes hard:** Large-scale machine learning training, if that is ever wanted — it
would need a separate compute path. Sub-minute latency, though nothing at Meridian requires
it. Processing genuinely enormous unstructured corpora.

**What we accept:** Warehouse compute cost scales with transformation frequency, so
discipline about refresh cadence is required. The object tier must be governed to stay a
landing zone; the moment transformation logic appears in it, we have drifted into a
worse-managed Option B. And a single-engineer architecture carries key-person risk, which
must be mitigated through documentation and version control rather than through
architecture.

---

## What would change this recommendation

I would revisit if any of the following became true:

- **Unstructured documents become the primary workload.** If parsing thousands of credit
  agreements becomes central rather than peripheral, the object tier grows in importance
  and warrants dedicated processing capability.
- **The team grows past three or four data engineers.** The operational cost of a lakehouse
  becomes affordable, and open formats become more valuable when more people are building
  on them.
- **A material machine learning workload appears.** Model training at scale is genuinely
  better served by a lakehouse.
- **Volume grows by two orders of magnitude.** Unlikely for a private credit manager, where
  portfolio growth is bounded by origination capacity, but it would change the arithmetic.
- **A regulatory or LP requirement mandates that data reside outside a vendor platform.**
  Then the object tier becomes the system of record and the warehouse becomes a serving
  layer over it — an evolution Option C permits without a rebuild, which is part of why I
  prefer it to Option A.

That last point is worth emphasising: Option C is not merely a compromise between A and B.
It is the option that preserves the ability to become either one later.

---

## Implementation phasing

| Phase | Scope | Outcome |
|---|---|---|
| 1 | Warehouse, RBAC, object landing tier, one source end to end | A real pipeline in production; assumptions tested against reality |
| 2 | Remaining API sources; retire the no-code automations they replace | Ingestion consolidated and owned |
| 3 | Canonical dimensional model; automated servicing-to-admin reconciliation | Single source of truth; the LP reporting risk addressed |
| 4 | Data quality framework, exception reporting, lineage documentation | Errors surface before they reach investors |
| 5 | Semantic layer, BI connection, governed agent access with output logging | Self-service, and the AI roadmap on a governed foundation |

Phase 1 should target one source rather than all of them. The purpose is to discover what
is wrong with this document before it is expensive to have been wrong.

---

## Open questions

1. Which system is authoritative when servicing and fund administration disagree? This is a
   business decision, not a technical one, and the reconciliation design depends on it.
2. What history must be retained for LP and regulatory purposes, and is the retention
   requirement on the raw payload or on the reported figures?
3. Does any vendor contract restrict extracting or storing data outside their platform?
4. What is the recovery time expectation if the warehouse is unavailable at quarter-end?
5. Which spreadsheets are genuinely authoritative sources rather than derived artifacts?
   These are usually the hardest sources to retire and the most dangerous to overlook.
