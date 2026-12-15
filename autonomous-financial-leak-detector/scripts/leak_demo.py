"""
AFLD - Autonomous Financial Leak Detector
CFO demo dashboard (Streamlit).

Adapted from scripts/demo_live.py (same 3-column layout), now wired to the
leak-detection Lambda deployed by terraform/.

Usage:
    uv run streamlit run scripts/leak_demo.py

Config (first match wins): env AFLD_BUCKET / AFLD_FUNCTION / AFLD_REGION,
then `terraform output` from ./terraform. If neither works, the app falls back
to Local mode (same deterministic engine, no Bedrock text).
"""

import html
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
sys.path.insert(0, str(ROOT / "src" / "lambdas"))
sys.path.insert(0, str(ROOT / "scripts"))

import review_ledger as rl  # noqa: E402

DATASETS = {
    "demo": {"label": "Demo scenarios (6 records)", "dir": "", "tx": "demo_transactions.json",
             "ct": "contracts_reference.json", "s3_tx": "data/demo_transactions.json",
             "s3_ct": "data/contracts_reference.json", "log": "review_log.jsonl"},
    "synthetic_100": {"label": "Synthetic stress test (100 records)", "dir": "synthetic_100",
                      "tx": "transactions.json", "ct": "contracts.json",
                      "s3_tx": "data/synthetic_100/transactions.json",
                      "s3_ct": "data/synthetic_100/contracts.json", "log": "review_log.jsonl"},
}
st.session_state.setdefault("dataset", "demo")
DS_KEY = st.session_state["dataset"]
DS = DATASETS[DS_KEY]
LEDGER = rl.Ledger(DATA_DIR / DS["dir"] / DS["log"])  # one review log per dataset
PAGE_SIZE = 20

CATEGORY_LABELS = {
    "DUPLICATE_BILLING": "Duplicate billing",
    "CONTRACT_CREEP": "Contract creep",
    "UNBILLED_REVENUE": "Unbilled revenue",
    "ZOMBIE_SUBSCRIPTION": "Zombie subscription",
    "COLD_START_DISCREPANCY": "Cold-start discrepancy",
    "NONE": "No issue",
}
STATUS_STYLE = {
    "LEAK_DETECTED": ("#dc3545", "LEAK DETECTED"),
    "REVIEW_REQUIRED": ("#fd7e14", "REVIEW REQUIRED"),
    "VALID": ("#28a745", "VALID"),
}


# -- Config -------------------------------------------------------------------
def _tf_output(name: str) -> str:
    try:
        out = subprocess.run(
            ["terraform", f"-chdir={ROOT / 'terraform'}", "output", "-raw", name],
            capture_output=True, text=True, timeout=15,
        )
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


@st.cache_resource
def load_config() -> dict:
    cfg = {
        "bucket": os.environ.get("AFLD_BUCKET") or _tf_output("s3_bucket_name"),
        "function": os.environ.get("AFLD_FUNCTION") or _tf_output("lambda_function_name"),
        "region": os.environ.get("AFLD_REGION", "us-east-1"),
    }
    cfg["live"] = False
    if cfg["bucket"] and cfg["function"]:
        try:
            import boto3
            ident = boto3.client("sts", region_name=cfg["region"]).get_caller_identity()
            cfg["account"] = ident["Account"]
            cfg["live"] = True
        except Exception:
            pass
    return cfg


CFG = load_config()
TRANSACTIONS = json.loads((DATA_DIR / DS["dir"] / DS["tx"]).read_text())
CONTRACTS = json.loads((DATA_DIR / DS["dir"] / DS["ct"]).read_text())

SCENARIO_TITLES = {
    "TXN-001": "Duplicate invoice - CloudHost Pro",
    "TXN-002": "Discount not applied - NimbusDesk Support",
    "TXN-003": "Service delivered, never invoiced - Orion Retail",
    "TXN-004": "Zombie license - SaaSTools Inc.",
    "TXN-005": "Control: two partial deliveries - SupplyMax",
    "TXN-006": "New account, no history - Aurora Foods",
}
TITLES = {
    x["transaction_id"]: (SCENARIO_TITLES.get(x["transaction_id"]) if DS_KEY == "demo"
                          else f"{x['vendor']} · {x['document_id']}")
    for x in TRANSACTIONS
}


# -- Audit execution ----------------------------------------------------------
def run_live() -> dict:
    import boto3
    s3 = boto3.client("s3", region_name=CFG["region"])
    for local, key in ((DS["tx"], DS["s3_tx"]), (DS["ct"], DS["s3_ct"])):
        s3.upload_file(str(DATA_DIR / DS["dir"] / local), CFG["bucket"], key)
    from botocore.config import Config
    lam = boto3.client("lambda", region_name=CFG["region"],
                       config=Config(read_timeout=330, retries={"max_attempts": 0}))
    payload = json.dumps({"transactions_key": DS["s3_tx"], "contracts_key": DS["s3_ct"]}).encode()
    resp = lam.invoke(FunctionName=CFG["function"], Payload=payload)
    body = json.loads(resp["Payload"].read())
    if resp.get("FunctionError"):
        raise RuntimeError(body.get("errorMessage", "Lambda error"))
    return body


def run_local() -> dict:
    os.environ["USE_BEDROCK"] = "false"
    import importlib
    import leak_detector_handler as h
    importlib.reload(h)
    return h.run(TRANSACTIONS, CONTRACTS)



# -- Trace rendering ----------------------------------------------------------
CSS = """
<style>
.trace{border-left:2px solid #3b4252;margin-left:10px;padding-left:18px}
.stage{position:relative;margin:0 0 14px 0;padding:10px 12px;background:#161a23;border:1px solid #262c3a;border-radius:8px}
.stage:before{content:"";position:absolute;left:-26px;top:16px;width:12px;height:12px;border-radius:50%;background:#3b4252;border:2px solid #0e1117}
.stage.ok:before{background:#2ea043}.stage.hit:before{background:#dc3545}.stage.warn:before{background:#fd7e14}.stage.off:before{background:#4b5263}
.stage h4{margin:0 0 4px 0;font-size:0.92rem;color:#e6edf3;display:flex;justify-content:space-between;gap:8px}
.stage .ms{font-weight:400;color:#8b949e;font-size:0.78rem;font-variant-numeric:tabular-nums}
.stage .sub{color:#9aa4b2;font-size:0.8rem;margin-bottom:6px}
.chk{display:flex;gap:8px;align-items:flex-start;padding:4px 0;border-top:1px solid #20263a;font-size:0.82rem}
.chk:first-of-type{border-top:none}
.pill{flex:none;min-width:84px;text-align:center;font-size:0.68rem;font-weight:600;letter-spacing:.03em;padding:2px 6px;border-radius:10px;margin-top:1px}
.p-find{background:#3d1a1f;color:#ff7b86}.p-none{background:#17301f;color:#56d364}.p-skip{background:#252a36;color:#8b949e}
.p-valid{background:#17301f;color:#56d364}
.chk .t{color:#d0d7de}.chk .d{color:#8b949e;font-size:0.76rem}
.kv{color:#9aa4b2;font-size:0.78rem;font-family:ui-monospace,Menlo,monospace}
.chip{display:inline-block;background:#202638;border:1px solid #2d3550;color:#9db4ff;border-radius:4px;padding:1px 6px;margin:2px 4px 0 0;font-size:0.72rem}
.verdict{font-size:0.86rem;color:#d0d7de}
.mini{display:flex;gap:18px;flex-wrap:wrap;margin-top:4px}
.hero{background:linear-gradient(135deg,#0f2a1d,#12202e);border:1px solid #1f4d36;border-radius:12px;padding:22px 26px}
.hero .lbl{color:#8fd3a8;font-size:0.8rem;letter-spacing:.08em;text-transform:uppercase}
.hero .big{color:#fff;font-size:3rem;font-weight:700;line-height:1.1;font-variant-numeric:tabular-nums}
.hero .sub{color:#a9c4b6;font-size:0.9rem;margin-top:6px}
.card{background:#161a23;border:1px solid #262c3a;border-radius:10px;padding:14px 16px;height:100%}
.card .lbl{color:#8b949e;font-size:0.74rem;letter-spacing:.06em;text-transform:uppercase}
.card .val{color:#e6edf3;font-size:1.7rem;font-weight:700;font-variant-numeric:tabular-nums}
.card .note{color:#8b949e;font-size:0.76rem}
.fine{color:#7d8590;font-size:0.74rem;margin-top:8px}
.mini div{font-size:0.74rem;color:#8b949e}.mini b{display:block;color:#e6edf3;font-size:0.92rem;font-variant-numeric:tabular-nums}
</style>
"""

OUTCOME_PILL = {
    "FINDING": ("p-find", "FINDING"),
    "NO_FINDING": ("p-none", "NO FINDING"),
    "CLEARED_AS_VALID": ("p-valid", "CLEARED"),
    "SKIPPED": ("p-skip", "SKIPPED"),
    "NOT_RUN": ("p-skip", "NOT NEEDED"),
}


def _e(x) -> str:
    return html.escape(str(x))


def _fmt_evidence(ev: dict) -> str:
    return "".join(f'<span class="chip">{_e(k)}: {_e(v)}</span>' for k, v in (ev or {}).items())


def render_trace(r: dict, txn: dict) -> str:
    tr = r.get("trace") or {}
    rules = tr.get("rules", {})
    bed = tr.get("bedrock", {})
    color, label = STATUS_STYLE[r["status"]]
    parts = []

    # 1. Ingest
    src = f"s3://{CFG['bucket']}/data/" if CFG["live"] else "local data files"
    n_rel = len(txn.get("related_documents", []))
    parts.append(
        f'<div class="stage ok"><h4><span>1 · Ingest</span></h4>'
        f'<div class="sub">Record and contract loaded from {_e(src)}</div>'
        f'<div class="kv">{_e(txn["document_id"])} · {_e(txn["vendor"])} · {_e(txn.get("po_number") or "no PO")}'
        f' · {n_rel} related document(s) · account age {_e(txn["account_age_days"])} days · '
        f'{_e(txn["prior_transaction_count"])} prior transactions</div></div>'
    )

    # 2. Deterministic checks
    rows = []
    for st_ in rules.get("steps", []):
        cls, txt = OUTCOME_PILL.get(st_["outcome"], ("p-skip", st_["outcome"]))
        detail = st_.get("note") or st_["what"]
        ev = _fmt_evidence(st_.get("evidence")) if st_["outcome"] in ("FINDING", "CLEARED_AS_VALID") else ""
        ms = f' · {st_["ms"]} ms' if "ms" in st_ else ""
        srcs = " · ".join(st_["sources"]) if st_["outcome"] not in ("SKIPPED", "NOT_RUN") else ""
        rows.append(
            f'<div class="chk"><span class="pill {cls}">{txt}</span><div><div class="t">{_e(st_["label"])}</div>'
            f'<div class="d">{_e(detail)}{_e(ms)}</div>'
            + (f'<div class="d">Data used: {_e(srcs)}</div>' if srcs else "")
            + (f"<div>{ev}</div>" if ev else "") + "</div></div>"
        )
    stage_cls = "hit" if r["status"] == "LEAK_DETECTED" else ("warn" if r["status"] == "REVIEW_REQUIRED" else "ok")
    parts.append(
        f'<div class="stage {stage_cls}"><h4><span>2 · Deterministic checks</span>'
        f'<span class="ms">{rules.get("ms", 0)} ms</span></h4>'
        f'<div class="sub">Business rules cross-check the record against the contract, PO and related documents. '
        f"They set the verdict and the amount.</div>{''.join(rows)}</div>"
    )

    # 3. Verdict (rules)
    amt = f" · ${r['recoverable_amount_usd']:,.2f}" if r["recoverable_amount_usd"] > 0 else ""
    parts.append(
        f'<div class="stage {stage_cls}"><h4><span>3 · Verdict (fixed before the model is called)</span></h4>'
        f'<div class="verdict"><b style="color:{color}">{label}</b> · {_e(CATEGORY_LABELS[r["leak_category"]])}{amt}</div></div>'
    )

    # 4. Bedrock
    if bed.get("invoked"):
        ok = bed.get("json_valid") and not bed.get("error")
        cls = "ok" if ok else "warn"
        stats = (
            f'<div class="mini"><div>Model<b>{_e(bed.get("model_id", "").split(".")[-1])}</b></div>'
            f'<div>Latency<b>{_e(bed.get("latency_ms") or bed.get("wall_ms"))} ms</b></div>'
            f'<div>Input tokens<b>{_e(bed.get("input_tokens", "n/a"))}</b></div>'
            f'<div>Output tokens<b>{_e(bed.get("output_tokens", "n/a"))}</b></div>'
            f'<div>Temperature<b>{_e(bed.get("temperature"))}</b></div></div>'
        )
        err = f'<div class="d" style="color:#fd7e14">Model call failed: {_e(bed["error"])}</div>' if bed.get("error") else ""
        parts.append(
            f'<div class="stage {cls}"><h4><span>4 · Amazon Bedrock writes the explanation</span></h4>'
            f'<div class="sub">The model receives the transaction and the fixed verdict. It cannot change the '
            f"status, category or amount.</div>{stats}{err}</div>"
        )
    else:
        parts.append(
            '<div class="stage off"><h4><span>4 · Amazon Bedrock</span></h4>'
            f'<div class="sub">{_e(bed.get("note", "Not invoked"))}</div></div>'
        )

    # 5. Guardrails / output validation
    g = bed.get("guardrail", {})
    if bed.get("invoked"):
        checks = ["JSON schema valid" if bed.get("json_valid") else "JSON invalid, deterministic text used"]
        if g.get("applies"):
            checks.append("Cold-start policy: action must not block the customer. "
                          + ("Model action replaced." if g.get("triggered") else "Passed."))
        checks.append("Status, category and amount unchanged by the model")
        parts.append(
            '<div class="stage ok"><h4><span>5 · Output validation</span></h4>'
            + "".join(f'<div class="d">✓ {_e(c)}</div>' if "invalid" not in c and "replaced" not in c
                      else f'<div class="d" style="color:#fd7e14">• {_e(c)}</div>' for c in checks)
            + "</div>"
        )

    # 6. Final
    parts.append(
        f'<div class="stage {stage_cls}"><h4><span>6 · Alert delivered</span>'
        f'<span class="ms">{_e(tr.get("total_ms", 0))} ms total · text source: {_e(r.get("reasoning_source"))}</span></h4>'
        f'<div class="verdict"><b>Why.</b> {_e(r["reasoning"])}</div>'
        f'<div class="verdict" style="margin-top:6px"><b>Action.</b> {_e(r["recommended_action"])}</div></div>'
    )
    return f'<div class="trace">{"".join(parts)}</div>'


# -- Page ---------------------------------------------------------------------
st.set_page_config(page_title="AFLD | Financial Leak Detector", layout="wide", page_icon="🛡️", initial_sidebar_state="expanded")
st.session_state.setdefault("report", None)
st.session_state.setdefault("reset_gen", 0)
st.markdown(CSS, unsafe_allow_html=True)

head, badge = st.columns([4, 1])
with head:
    st.title("🛡️ Autonomous Financial Leak Detector")
    st.caption(f"Agentic workflow · Amazon Bedrock · Deterministic contract checks · Terraform · `{CFG['region']}`")
with badge:
    if CFG["live"]:
        st.success("🟢 AWS Live")
        st.caption(f"Account `{CFG['account']}`")
    else:
        st.warning("🟡 Local mode")
        st.caption("Deterministic engine, no Bedrock text")

report = st.session_state.report

def _reset_report() -> None:
    st.session_state.report = None


with st.sidebar:
    st.subheader("📂 Dataset")
    st.selectbox("Records to audit", list(DATASETS), format_func=lambda k: DATASETS[k]["label"],
                 key="dataset", on_change=_reset_report)
    if DS_KEY != "demo":
        st.caption("Synthetic data from scripts/make_synthetic.py. Review decisions are kept in a separate log.")
    st.divider()
    st.subheader("👤 Reviewer")
    st.text_input("Your name", key="reviewer", placeholder="e.g. Ana Pérez",
                  help="Recorded with every decision in the review log. Required to approve, adjust, reject or record cash.")
    st.caption("Decisions in the review queue are saved under this name.")

# CFO impact panel
def render_impact(report: dict) -> None:
    sm = report["summary"]
    fi = sm["financial_impact"]
    left, right = st.columns([1.15, 1])
    with left:
        st.markdown(
            f"""<div class="hero"><div class="lbl">Flagged by rules</div>
            <div class="big">${fi['recoverable_now_usd']:,.0f}</div>
            <div class="sub">{sm['leaks_detected']} leaks flagged across {sm['total_transactions']} audited records. Not confirmed until a reviewer approves each one below.
            Includes ${fi['one_time_usd']:,.0f} claimable once and ${fi['recurring_monthly_usd']:,.0f} lost every month until fixed.</div></div>""",
            unsafe_allow_html=True,
        )
        c1, c2, c3 = st.columns(3)
        c1.markdown(f'<div class="card"><div class="lbl">12-month impact</div><div class="val">${fi["twelve_month_impact_usd"]:,.0f}</div>'
                    f'<div class="note">One-time recoveries plus recurring leaks stopped for a year</div></div>', unsafe_allow_html=True)
        c2.markdown(f'<div class="card"><div class="lbl">Recurring, annualized</div><div class="val">${fi["recurring_annualized_usd"]:,.0f}</div>'
                    f'<div class="note">${fi["recurring_monthly_usd"]:,.0f} per month x 12</div></div>', unsafe_allow_html=True)
        c3.markdown(f'<div class="card"><div class="lbl">Awaiting human review</div><div class="val">${sm["under_review_usd"]:,.0f}</div>'
                    f'<div class="note">Not counted above. {sm["review_required"]} item, {sm["valid"]} cleared as valid</div></div>', unsafe_allow_html=True)
    with right:
        cats = fi["by_category"]
        order = sorted(cats, key=lambda c: cats[c]["recoverable_now_usd"] + cats[c]["annualized_usd"])
        names = [CATEGORY_LABELS[c] for c in order]
        now = [cats[c]["recoverable_now_usd"] for c in order]
        fut = [max(cats[c]["annualized_usd"] - cats[c]["recoverable_now_usd"], 0) for c in order]
        fig = go.Figure()
        fig.add_bar(y=names, x=now, orientation="h", name="Recoverable now", marker_color="#2ea043",
                    hovertemplate="%{y}: $%{x:,.0f} now<extra></extra>")
        fig.add_bar(y=names, x=fut, orientation="h", name="Further 11 months if not fixed", marker_color="#2f5d8a",
                    hovertemplate="%{y}: $%{x:,.0f} more over 11 months<extra></extra>")
        fig.update_layout(
            barmode="stack", height=270, margin=dict(l=0, r=10, t=28, b=0),
            title=dict(text="Money at stake by leak type (USD)", font=dict(size=13, color="#cdd6f4"), x=0),
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", font=dict(color="#a6adc8", size=11),
            legend=dict(orientation="h", y=-0.15, x=0), xaxis=dict(gridcolor="#262c3a", tickprefix="$", tickformat=",.0f"),
            yaxis=dict(automargin=True),
        )
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})
    st.markdown(f'<div class="fine">{fi["assumption"]} Synthetic demo data.</div>', unsafe_allow_html=True)


def _go(key: str, delta: int) -> None:
    st.session_state[key] += delta


def _pages(total: int) -> int:
    return max(1, -(-total // PAGE_SIZE))


def _page_key(name: str) -> str:
    return f"page_{name}_{DS_KEY}"


def page_slice(items: list, name: str) -> list:
    """Items for the current page of list `name` (page is clamped if the list shrank)."""
    key = _page_key(name)
    page = min(max(st.session_state.get(key, 0), 0), _pages(len(items)) - 1)
    st.session_state[key] = page
    return items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]


def page_bar(name: str, total: int, where: str) -> None:
    pages = _pages(total)
    if pages <= 1:
        return
    key = _page_key(name)
    page = st.session_state.get(key, 0)
    c1, c2, c3 = st.columns([1, 2, 1])
    c1.button("◀ Prev", key=f"{key}_prev_{where}", disabled=page == 0, on_click=_go, args=(key, -1))
    c2.markdown(f'<div style="text-align:center;color:#a6adc8;font-size:0.85rem;padding-top:6px">Page {page + 1} of {pages} · '
                f'{page * PAGE_SIZE + 1}–{min((page + 1) * PAGE_SIZE, total)} of {total}</div>', unsafe_allow_html=True)
    c3.button("Next ▶", key=f"{key}_next_{where}", disabled=page >= pages - 1, on_click=_go, args=(key, 1))


def build_receipts(report: dict) -> list[dict]:
    by_id = {t["transaction_id"]: t for t in TRANSACTIONS}
    return [rl.build_receipt(r, by_id[r["transaction_id"]], report) for r in rl.flaggable(report["results"])]


def render_funnel(receipts: list[dict]) -> None:
    f = LEDGER.funnel(receipts)
    c1, c2, c3, c4 = st.columns(4)
    c1.markdown(f'<div class="card"><div class="lbl">Flagged by rules</div><div class="val">${f["flagged_usd"]:,.0f}</div>'
                f'<div class="note">{len(receipts)} flags, including items under review</div></div>', unsafe_allow_html=True)
    c2.markdown(f'<div class="card"><div class="lbl">Confirmed by reviewer</div><div class="val">${f["confirmed_usd"]:,.0f}</div>'
                f'<div class="note">{f["counts"]["PENDING"]} pending · {f["decided"]} decided</div></div>', unsafe_allow_html=True)
    c3.markdown(f'<div class="card"><div class="lbl">Cash recovered</div><div class="val">${f["recovered_usd"]:,.0f}</div>'
                f'<div class="note">Money actually received</div></div>', unsafe_allow_html=True)
    rate = "n/a" if f["override_rate"] is None else f'{f["override_rate"]:.0%}'
    c4.markdown(f'<div class="card"><div class="lbl">Reviewer disagrees</div><div class="val">{rate}</div>'
                f'<div class="note">{f["overridden"]} of {f["decided"]} decisions adjusted or rejected</div></div>', unsafe_allow_html=True)


def render_review_queue(report: dict, receipts: list[dict]) -> None:
    st.subheader("🧾 Review queue")
    st.caption("The agent flags and assembles the evidence. A person approves before anything touches billing or a customer account. "
               "Every decision is kept, including overrides.")
    reviewer = st.session_state.get("reviewer", "")
    state = LEDGER.state()
    results = {r["transaction_id"]: r for r in report["results"]}
    flt = st.radio("Show", ["All", "Pending", "Decided"], horizontal=True, key=f"qfilter_{DS_KEY}")

    def _pending(rc):
        return state.get(rc["flag_key"], {}).get("decision", rl.PENDING) == rl.PENDING
    shown = [rc for rc in receipts if flt == "All" or (flt == "Pending") == _pending(rc)]
    if not shown:
        st.info("No flags match this filter.")
    page_items = page_slice(shown, "queue")
    page_bar("queue", len(shown), "top")
    for rc in page_items:
        s = state.get(rc["flag_key"])
        decision = s["decision"] if s else rl.PENDING
        icon = {"PENDING": "⏳", "APPROVED": "✅", "ADJUSTED": "✏️", "REJECTED": "❌"}[decision]
        title = f"{icon} {rc['transaction_id']} · {CATEGORY_LABELS[rc['leak_category']]} · ${rc['flagged_usd']:,.2f} flagged · {decision.title()}"
        with st.expander(title, expanded=(decision == rl.PENDING)):
            res = results[rc["transaction_id"]]
            left, right = st.columns([1.2, 1])
            with left:
                st.markdown("**Receipt**")
                rec = rc["records_compared"]
                st.markdown(
                    f"- **Rule fired:** {rc['rule']['label'] or 'n/a'} (`{rc['rule']['check']}`)\n"
                    f"- **Records compared:** {rec['document']}"
                    + (f", {', '.join(rec['related_documents'])}" if rec["related_documents"] else "")
                    + f" · PO {rec['purchase_order'] or 'none'}\n"
                    f"- **Data used:** {', '.join(rec['data_sources']) or 'n/a'}\n"
                    f"- **Evidence:** {', '.join(f'{k}={v}' for k, v in rc['rule']['evidence'].items()) or 'n/a'}\n"
                    f"- **Explanation by:** {rc['text_source']}" + (f" ({rc['model_id']})" if rc["model_id"] else "")
                )
                st.markdown(f"**Why:** {res['reasoning']}")
                contract = CONTRACTS["contracts"].get(rec["purchase_order"] or "")
                if contract:
                    with st.expander("Contract clause on file"):
                        st.json(contract)
                if s and s["history"]:
                    with st.expander(f"History ({len(s['history'])} events)"):
                        for ev in s["history"]:
                            if ev["type"] == "decision":
                                why = f" · {rl.REASON_CODES.get(ev['reason_code'], '')}" if ev["reason_code"] else ""
                                st.caption(f"{ev['ts']} · {ev['reviewer']} · {ev['decision']} · ${ev['confirmed_usd']:,.2f}{why}"
                                           + (f" · “{ev['note']}”" if ev["note"] else ""))
                            else:
                                st.caption(f"{ev['ts']} · {ev['reviewer']} · recovered ${ev['amount_usd']:,.2f}")
            with right:
                k = rc["flag_key"]
                wk = f"{k}|{st.session_state.reset_gen}"  # widget key suffix; bumped on reset
                choice = st.radio("Decision", ["Approve as flagged", "Adjust amount", "Reject"], key=f"dec_{wk}", horizontal=False)
                adj = None
                if choice == "Adjust amount":
                    adj = st.number_input("Confirmed amount (USD)", min_value=0.0, max_value=float(rc["flagged_usd"]),
                                          value=float(rc["flagged_usd"]) / 2, step=50.0, key=f"adj_{wk}")
                code = None
                if choice != "Approve as flagged":
                    code = st.selectbox("Reason", list(rl.REASON_CODES), format_func=rl.REASON_CODES.get, key=f"rc_{wk}")
                note = st.text_input("Note (optional)", key=f"note_{wk}")
                if not reviewer.strip():
                    st.warning("Enter your name under **Reviewer** in the left sidebar first.")
                if st.button("Record decision", key=f"btn_{wk}", type="primary"):
                    mapped = {"Approve as flagged": rl.APPROVED, "Adjust amount": rl.ADJUSTED, "Reject": rl.REJECTED}[choice]
                    try:
                        LEDGER.decide(rc, mapped, reviewer, confirmed_usd=adj, reason_code=code, note=note)
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))
                if s and s["confirmed_usd"] > 0:
                    st.divider()
                    owed = round(s["confirmed_usd"] - s["recovered_usd"], 2)
                    st.caption(f"Confirmed ${s['confirmed_usd']:,.2f} · recovered ${s['recovered_usd']:,.2f} · outstanding ${owed:,.2f}")
                    if owed > 0:
                        got = st.number_input("Cash received (USD)", min_value=0.0, max_value=float(owed), value=float(owed),
                                              step=50.0, key=f"rec_{wk}")
                        if st.button("Record recovery", key=f"recbtn_{wk}"):
                            try:
                                LEDGER.record_recovery(k, got, reviewer)
                                st.rerun()
                            except ValueError as exc:
                                st.error(str(exc))

    page_bar("queue", len(shown), "bottom")
    by_rule = LEDGER.overrides_by_rule()
    if by_rule:
        st.markdown("**Where reviewers disagree with the rules**")
        for rule, d in sorted(by_rule.items()):
            reasons = ", ".join(f"{rl.REASON_CODES[c]} ×{n}" for c, n in d["reasons"].items()) or "no overrides"
            st.caption(f"`{rule}`: {d['overridden']} of {d['decided']} overridden · {reasons}")
    if st.button("Reset demo decisions"):
        LEDGER.reset()
        st.session_state.reset_gen += 1
        st.rerun()


if report:
    render_impact(report)
    _receipts = build_receipts(report)
    render_funnel(_receipts)
else:
    _receipts = []
    st.info("Run the audit to see how much money can be recovered.")

st.divider()
col_in, col_agent, col_res = st.columns([1, 1.2, 1.6])

# LEFT - dataset
with col_in:
    st.subheader("📥 Transactions")
    all_ids = [t["transaction_id"] for t in TRANSACTIONS]
    ids = page_slice(all_ids, "records")
    page_bar("records", len(all_ids), "top")
    sel = st.selectbox("Record", ids, format_func=lambda i: f"{i} · {TITLES[i]}", label_visibility="collapsed")
    txn = next(t for t in TRANSACTIONS if t["transaction_id"] == sel)
    st.markdown(
        f"""<div style="background:#1e1e2e;border-radius:8px;padding:14px;border-left:4px solid #89b4fa">
        <div style="font-size:1.6rem;font-weight:700;color:#89b4fa">${txn['amount_usd']:,.2f}</div>
        <div style="color:#cdd6f4;font-size:0.9rem">{txn['vendor']}</div>
        <div style="color:#a6adc8;font-size:0.82rem;margin-top:4px">{txn['description']}</div></div>""",
        unsafe_allow_html=True,
    )
    if txn.get("prior_transaction_count", 1) == 0:
        st.caption("🆕 No transaction history: the agent validates against the signed contract and a reference cohort.")
    with st.expander("Raw record"):
        st.json(txn)
    with st.expander("🔍 Contract / PO reference"):
        st.json((CONTRACTS["contracts"].get(txn.get("po_number") or "")) or {"note": "No PO on this record"})
    st.divider()
    run_btn = st.button(f"🚀 Run full audit ({len(TRANSACTIONS)} records)", type="primary", use_container_width=True)

# CENTER - agent trace
with col_agent:
    st.subheader("🤖 Agent Reasoning")
    st.caption("Rules decide the verdict. Bedrock explains it in business language. Every step below is recorded from the real run.")
    if run_btn:
        with st.status("⚙️ Running audit...", expanded=True) as status:
            try:
                if CFG["live"]:
                    st.write(f"📤 Uploading data to `s3://{CFG['bucket']}/data/`")
                    t0 = time.time()
                    st.write("⚡ Invoking Lambda (deterministic checks, then Bedrock)...")
                    st.session_state.report = run_live()
                    st.write(f"✅ Done in {time.time() - t0:.1f}s · report saved to `{st.session_state.report.get('report_s3_key')}`")
                else:
                    st.write("🖥️ Running the engine locally (no AWS)...")
                    st.session_state.report = run_local()
                status.update(label="✅ Audit complete", state="complete")
            except Exception as exc:
                status.update(label="❌ Audit failed", state="error")
                st.error(str(exc))
        st.rerun()
    elif report:
        r_sel = next((r for r in report["results"] if r["transaction_id"] == sel), None)
        if r_sel:
            st.caption(f"Audit trace for **{sel}** · {TITLES[sel]}. Pick another record on the left to compare.")
            st.markdown(render_trace(r_sel, txn), unsafe_allow_html=True)
            bed = (r_sel.get("trace") or {}).get("bedrock", {})
            if bed.get("invoked"):
                with st.expander("Prompt sent to Bedrock"):
                    st.code(bed.get("prompt", ""), language="text")
                with st.expander("Raw model response"):
                    st.code(bed.get("raw_response", bed.get("error", "")), language="json")
        if report.get("model_id"):
            st.caption(f"Model: `{report['model_id']}`")
    else:
        st.info(f"👈 Click **Run full audit** to watch the agent evaluate all {len(TRANSACTIONS)} records.")
        if DS_KEY == "demo":
            st.markdown(
                """
                **What it demonstrates**
                1. Duplicate billing across invoice numbers
                2. Contract creep (agreed discount not applied)
                3. Revenue leakage (delivered, never invoiced)
                4. Zombie subscription (no users, no cost center)
                5. A legitimate control case that must stay **VALID**
                6. A brand-new account: cold-start mode, flagged for review without blocking the customer
                """
            )
        else:
            st.markdown("**Synthetic stress test.** Generated records: clear leaks, near-misses that must stay "
                        "VALID, and a few hard cases the rules are expected to miss. Not real data.")

# RIGHT - results
with col_res:
    st.subheader("📋 Alerts")
    if not report:
        st.info("📡 System ready. No results yet.")
    else:
        _alerts = page_slice(report["results"], "alerts")
        page_bar("alerts", len(report["results"]), "top")
        for r in _alerts:
            color, label = STATUS_STYLE[r["status"]]
            amount = f" · ${r['recoverable_amount_usd']:,.2f}" if r["recoverable_amount_usd"] > 0 else ""
            cold = " · 🆕 cold-start" if r["is_cold_start"] else ""
            st.markdown(
                f"""<div style="border-left:5px solid {color};padding:6px 12px;margin-top:10px">
                <b style="color:{color}">{label}</b> · {r['transaction_id']} · {CATEGORY_LABELS[r['leak_category']]}{amount}{cold}</div>""",
                unsafe_allow_html=True,
            )
            st.markdown(f"**Why:** {r['reasoning']}")
            st.markdown(f"**Action:** {r['recommended_action']}")
            with st.expander("JSON"):
                st.json(r)
        page_bar("alerts", len(report["results"]), "bottom")
        st.divider()
        s = report["summary"]
        st.markdown(
            f"### 💰 Total recoverable cash: ${s['total_recoverable_cash_usd']:,.2f} USD\n"
            f"{s['alerts']} alerts ({s['leaks_detected']} leaks, {s['review_required']} for review) · "
            f"{s['valid']} valid of {s['total_transactions']}"
        )
        st.download_button("⬇️ Download report JSON", json.dumps(report, indent=2), "leak_report.json", "application/json")

if report:
    st.divider()
    render_review_queue(report, _receipts)

st.divider()
st.caption("🛡️ AFLD · Autonomous Financial Leak Detector · Rocío Baigorria")
