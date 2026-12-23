#!/usr/bin/env python3
"""Render audit.json (repo-audit/v1) as one self-contained HTML report.

Usage: render_report.py audit.json --out report.html [--previous old-audit.json]
Deterministic and standard library only: the page shows what the document holds.
"""
import argparse
import html
import json
import os
import sys
import tempfile

PRI = ["P0", "P1", "P2", "P3", "P4"]

CSS = """
:root{--bg:#f6f5f1;--card:#fff;--ink:#1c1b19;--mute:#6b6862;--line:#e3e0d8;--accent:#2f5d50;
--good:#2e7d4f;--warn:#b7791f;--bad:#b3261e;--p0:#b3261e;--p1:#c2571a;--p2:#b7791f;--p3:#4a6fa5;--p4:#6b6862}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#161614;--card:#1f1e1b;--ink:#ece9e2;
--mute:#a09c93;--line:#34322d;--accent:#7fbfa9;--good:#6cc08b;--warn:#e0b05a;--bad:#f0817a;
--p0:#f0817a;--p1:#f0a06a;--p2:#e0b05a;--p3:#8fb0e0;--p4:#a09c93}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.55 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1040px;margin:0 auto;padding:32px 16px 80px}
h1{font-size:28px;margin:0 0 4px;letter-spacing:-.01em}h2{font-size:19px;margin:40px 0 12px}
h3{font-size:15px;margin:0 0 6px}p{margin:0 0 10px}.mute{color:var(--mute)}
code,.mono{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin:0 0 12px}
.hero{display:grid;grid-template-columns:auto 1fr;gap:24px;align-items:center}
.ring{width:132px;height:132px}.ring text{font:600 34px ui-sans-serif,system-ui;fill:var(--ink)}
.ring .of{font:13px ui-sans-serif,system-ui;fill:var(--mute)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:12px}
.bar{height:7px;background:var(--line);border-radius:4px;overflow:hidden;margin:6px 0 8px}
.bar i{display:block;height:100%;border-radius:4px}
.row{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
.pill{display:inline-block;border:1px solid currentColor;border-radius:999px;padding:0 8px;font-size:12px;
font-weight:600;white-space:nowrap}
.P0{color:var(--p0)}.P1{color:var(--p1)}.P2{color:var(--p2)}.P3{color:var(--p3)}.P4{color:var(--p4)}
.tag{font-size:12px;color:var(--mute);border:1px solid var(--line);border-radius:4px;padding:0 6px}
.filters{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 12px}
.filters button{font:inherit;font-size:13px;background:var(--card);color:var(--ink);border:1px solid var(--line);
border-radius:999px;padding:3px 12px;cursor:pointer}.filters button[aria-pressed=true]{background:var(--ink);color:var(--bg)}
details{border-top:1px solid var(--line);padding:10px 0}details:first-of-type{border-top:0}
summary{cursor:pointer;display:flex;gap:10px;align-items:baseline;list-style:none}
summary::-webkit-details-marker{display:none}summary b{font-weight:600;flex:1}
.kv{display:grid;grid-template-columns:90px 1fr;gap:4px 12px;margin:10px 0 0}.kv dt{color:var(--mute)}.kv dd{margin:0}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 10px 6px 0;border-bottom:1px solid var(--line);
vertical-align:top}th{color:var(--mute);font-weight:500;font-size:13px}
.up{color:var(--good)}.down{color:var(--bad)}.banner{border-left:4px solid var(--warn)}
ul{margin:0;padding-left:18px}a{color:var(--accent)}
.Strong,.Now{color:var(--good)}.Worth,.Next{color:var(--warn)}.Speculative,.Later{color:var(--mute)}
.ba{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:10px 0}.ba>div{border:1px solid var(--line);
border-radius:8px;padding:8px 12px}.ba h4{margin:0 0 4px;font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--mute)}
.task{margin:10px 0 0;border-top:1px dashed var(--line);padding-top:8px}
pre.brief{white-space:pre-wrap;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:10px;
font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;margin:8px 0 0;max-height:320px;overflow:auto}
button.copy{font:inherit;font-size:12px;background:var(--card);color:var(--ink);border:1px solid var(--line);
border-radius:6px;padding:2px 10px;cursor:pointer}
@media (max-width:600px){.ba{grid-template-columns:1fr}}
@media (max-width:600px){.hero{grid-template-columns:1fr}.kv{grid-template-columns:1fr}}
"""

JS = """
const st={p:'all',t:'all'};
function apply(){document.querySelectorAll('details[data-p]').forEach(d=>{
d.hidden=!((st.p==='all'||d.dataset.p===st.p)&&(st.t==='all'||d.dataset.t===st.t))})}
document.querySelectorAll('.filters button').forEach(b=>b.addEventListener('click',()=>{
st[b.dataset.k]=b.dataset.v;document.querySelectorAll('.filters button[data-k="'+b.dataset.k+'"]')
.forEach(x=>x.setAttribute('aria-pressed',x===b));apply()}));
document.querySelectorAll('button.copy').forEach(b=>b.addEventListener('click',()=>{
const pre=document.querySelector('pre[data-brief="'+b.dataset.for+'"]');if(!pre)return;
navigator.clipboard.writeText(pre.textContent).then(()=>{b.textContent='Copied';setTimeout(()=>{b.textContent='Copy brief'},1500)},
()=>{const r=document.createRange();r.selectNodeContents(pre);const s=getSelection();s.removeAllRanges();s.addRange(r)})}));
"""

TASK_ROWS = [("goal", "Goal"), ("scope", "Scope"), ("do_not_touch", "Do not touch"), ("steps", "Steps"),
             ("failing_test", "Failing test"), ("acceptance", "Acceptance"), ("decisions", "Decisions")]


def e(v):
    return html.escape("" if v is None else str(v))


def tone(score):
    if score is None:
        return "var(--mute)"
    return "var(--good)" if score >= 8 else "var(--warn)" if score >= 6 else "var(--bad)"


def fmt(score):
    if score is None:
        return "n/a"
    return f"{score:.1f}".rstrip("0").rstrip(".") if isinstance(score, float) else str(score)


def ring(score):
    r, c = 56, 2 * 3.14159265 * 56
    frac = max(0.0, min(1.0, (score or 0) / 10))
    return (f'<svg class="ring" viewBox="0 0 132 132" role="img" aria-label="Score {e(fmt(score))} out of 10">'
            f'<circle cx="66" cy="66" r="{r}" fill="none" stroke="var(--line)" stroke-width="10"/>'
            f'<circle cx="66" cy="66" r="{r}" fill="none" stroke="{tone(score)}" stroke-width="10" '
            f'stroke-linecap="round" stroke-dasharray="{c * frac:.1f} {c:.1f}" transform="rotate(-90 66 66)"/>'
            f'<text x="66" y="72" text-anchor="middle">{e(fmt(score))}</text>'
            f'<text class="of" x="66" y="92" text-anchor="middle">out of 10</text></svg>')


def delta(cur, prev):
    if cur is None or prev is None:
        return ""
    d = round(cur - prev, 1)
    if d == 0:
        return ' <span class="mute">(no change)</span>'
    return f' <span class="{"up" if d > 0 else "down"}">({"+" if d > 0 else ""}{fmt(d)})</span>'


def items(xs):
    return "<ul>" + "".join(f"<li>{e(x)}</li>" for x in xs) + "</ul>" if xs else ""


def as_list(v):
    if v is None or v == "":
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def brief_text(item_id, title, task, context=()):
    """Plain-text brief: everything an agent needs to implement the item, nothing else."""
    lines = [f"{item_id}: {title}"]
    lines += [f"{k}: {v}" for k, v in context if v]
    for key, label in TASK_ROWS:
        vals = as_list(task.get(key))
        if not vals:
            continue
        if key in ("goal", "failing_test"):
            lines.append(f"{label}: {' '.join(str(v) for v in vals)}")
        elif key == "steps":
            lines.append(f"{label}:")
            lines += [f"  {n}. {v}" for n, v in enumerate(vals, 1)]
        else:
            lines.append(f"{label}:")
            lines += [f"  - {v}" for v in vals]
    lines.append("Write the failing test first; it must fail on the current HEAD and pass after the change.")
    return "\n".join(lines)


def task_block(item_id, title, task, context=()):
    if not task:
        return ""
    rows = []
    for key, label in TASK_ROWS:
        vals = as_list(task.get(key))
        if not vals:
            continue
        if key in ("goal", "failing_test"):
            rows.append((label, e(" ".join(str(v) for v in vals))))
        elif key in ("scope", "do_not_touch"):
            rows.append((label, "".join(f'<div class="mono">{e(v)}</div>' for v in vals)))
        elif key == "steps":
            rows.append((label, "<ol>" + "".join(f"<li>{e(v)}</li>" for v in vals) + "</ol>"))
        else:
            rows.append((label, items(vals)))
    ready = ('<span class="pill P1">needs decision</span>' if as_list(task.get("decisions"))
             else '<span class="pill Now">ready for an agent</span>')
    return ('<div class="task"><div class="row"><h3>Task</h3><span>' + ready +
            f' <button class="copy" data-for="{e(item_id)}">Copy brief</button></span></div>'
            '<dl class="kv">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>"
            f'<details><summary class="mute">Brief</summary><pre class="brief" data-brief="{e(item_id)}">'
            f"{e(brief_text(item_id, title, task, context))}</pre></details></div>")


def evidence_lines(evs):
    parts = []
    for x in as_list(evs):
        if isinstance(x, dict):
            line = ":" + e(x.get("line")) if x.get("line") else ""
            parts.append(f'<div class="mono">{e(x.get("file"))}{line}'
                         f' <span class="mute">{e(x.get("note"))}</span></div>')
        else:
            parts.append(f'<div class="mono">{e(x)}</div>')
    return "".join(parts)


def _sorted_issues(a):
    return sorted(
        a.get("issues", []),
        key=lambda i: (PRI.index(i.get("priority", "P4")) if i.get("priority") in PRI else 9, i.get("id", "")),
    )


def render_header(a, prev, issues, counts):
    repo, score, method = a.get("repo", {}), a.get("score", {}), a.get("method", {})
    out = []
    w = out.append
    w(f'<h1>{e(repo.get("name") or "Repository audit")}</h1>')
    w(f'<p class="mute mono">{e(repo.get("date"))} · {e(repo.get("branch"))} @ {e((repo.get("head") or "")[:10])}</p>')
    w('<div class="card banner"><b>Private document.</b> Not for the repository, its docs, or any public place. Do not commit or publish it.</div>')
    if method.get("partial"):
        w('<div class="card banner">Partial audit: the agent evaluation or research was skipped. Scores marked "inspected" were not measured.</div>')
    w('<div class="card hero">' + ring(score.get("overall")) + "<div>")
    w(f'<p>{e(a.get("summary"))}</p>')
    prev_overall = (prev or {}).get("score", {}).get("overall")
    if prev_overall is not None:
        w(f'<p class="mute">Previous audit: {e(fmt(prev_overall))}{delta(score.get("overall"), prev_overall)}</p>')
    if score.get("cap"):
        w(f'<p><span class="pill P1">capped</span> {e(score["cap"])}</p>')
    w("<p>" + " ".join(f'<span class="pill {p}">{p} · {counts[p]}</span>' for p in PRI) + "</p></div></div>")
    return "".join(out)


def render_journeys(a):
    proj = a.get("project")
    if not proj:
        return ""
    out = []
    w = out.append
    w("<h2>What it is for</h2><div class='card'>")
    w(f'<p>{e(proj.get("purpose"))}</p>')
    if proj.get("journeys"):
        cls = {"works": "up", "broken": "down"}
        w("<table><tr><th>Core journey</th><th>Status</th><th>Entry point</th><th>Evidence</th></tr>" + "".join(
            f'<tr><td>{e(j.get("name"))}</td><td class="{cls.get(j.get("status"), "")}">{e(j.get("status"))}</td>'
            f'<td class="mono">{e(j.get("entry"))}</td><td>{e(j.get("evidence"))} '
            + " ".join(f'<span class="tag mono">{e(i)}</span>' for i in j.get("issues", [])) + "</td></tr>"
            for j in proj["journeys"]) + "</table>")
    w("</div>")
    return "".join(out)


def render_findings(a):
    if not a.get("key_findings"):
        return ""
    out = []
    w = out.append
    w("<h2>Key findings</h2>")
    for k in a["key_findings"]:
        refs = " ".join(f'<span class="tag mono">{e(i)}</span>' for i in k.get("issues", []))
        w(f'<div class="card"><h3>{e(k.get("title"))}</h3><p>{e(k.get("detail"))}</p>{refs}</div>')
    return "".join(out)


def render_scores(a, prev):
    score = a.get("score", {})
    pdims = {d["key"]: d.get("score") for d in (prev or {}).get("score", {}).get("dimensions", [])}
    out = []
    w = out.append
    w('<h2>Score by dimension</h2><div class="grid">')
    for d in score.get("dimensions", []):
        s = d.get("score")
        w('<div class="card"><div class="row"><h3>' + e(d.get("name")) + "</h3><span><b>" + e(fmt(s)) + "</b>"
          + delta(s, pdims.get(d.get("key"))) + "</span></div>")
        w(f'<div class="bar"><i style="width:{(s or 0) * 10}%;background:{tone(s)}"></i></div>')
        w(f'<p>{e(d.get("rationale"))}</p>')
        if d.get("to_ten"):
            w(f'<p class="mute">To reach 10: {e(d["to_ten"])}</p>')
        w(f'<p class="mute" style="font-size:12px">weight {e(d.get("weight"))} · {e(d.get("basis"))}</p></div>')
    w("</div>")
    return "".join(out)


def render_agent(a):
    ag = a.get("agent")
    if not ag:
        return ""
    out = []
    w = out.append
    w("<h2>Agent readiness</h2><div class='card'>")
    w(f'<div class="row"><h3>{e(ag.get("surface"))}</h3><b>{e(fmt(ag.get("score")))} / 10</b></div>')
    facts = [("Harness", ag.get("harness")), ("Standard", ag.get("standard")), ("Readiness", ag.get("readiness")),
             ("Gate", ag.get("gate")), ("Basis", ag.get("basis"))]
    w('<dl class="kv">' + "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in facts if v is not None) + "</dl>")
    if ag.get("areas"):
        w("<table><tr><th>Area</th><th>Score</th></tr>" + "".join(
            f'<tr><td>{e(x.get("name"))}</td><td>{e(x.get("score"))}</td></tr>' for x in ag["areas"]) + "</table>")
    w(items(ag.get("notes")) + "</div>")
    return "".join(out)


def render_strengths(a):
    if not a.get("strengths"):
        return ""
    out = []
    w = out.append
    w('<h2>Strengths</h2><div class="grid">')
    for s in a["strengths"]:
        w(f'<div class="card"><h3>{e(s.get("title"))}</h3><p>{e(s.get("detail"))}</p><span class="mono mute">{e(s.get("evidence"))}</span></div>')
    w("</div>")
    return "".join(out)


def render_issues(issues, counts):
    out = []
    w = out.append
    w(f"<h2>Issues ({len(issues)})</h2>")
    tags = sorted({i.get("tag") for i in issues if i.get("tag")})
    w('<div class="filters">' + "".join(
        f'<button data-k="p" data-v="{v}" aria-pressed="{str(v == "all").lower()}">{v}</button>' for v in ["all"] + [p for p in PRI if counts[p]]) + "</div>")
    w('<div class="filters">' + "".join(
        f'<button data-k="t" data-v="{e(v)}" aria-pressed="{str(v == "all").lower()}">{e(v)}</button>' for v in ["all"] + tags) + "</div>")
    w('<div class="card">')
    for i in issues:
        ev = evidence_lines(i.get("evidence"))
        rows = [("Evidence", ev), ("Impact", e(i.get("impact"))), ("Verified", e(i.get("verified"))),
                ("Fix", e(i.get("fix"))), ("Effort", e(i.get("effort"))), ("Confidence", e(i.get("confidence")))]
        ctx = [("Priority", f'{i.get("priority")} {i.get("tag")}'), ("Problem", i.get("impact")), ("Fix", i.get("fix"))]
        w(f'<details data-p="{e(i.get("priority"))}" data-t="{e(i.get("tag"))}"><summary>'
          f'<span class="pill {e(i.get("priority"))}">{e(i.get("priority"))}</span><b>{e(i.get("title"))}</b>'
          f'<span class="tag">{e(i.get("tag"))}</span><span class="mono mute">{e(i.get("id"))}</span></summary>'
          '<dl class="kv">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows if v) + "</dl>"
          + task_block(i.get("id"), i.get("title"), i.get("task"), ctx) + "</details>")
    if not issues:
        w('<p class="mute">No issues recorded.</p>')
    w("</div>")
    return "".join(out)


def render_architecture(a):
    arch = a.get("architecture")
    if not (arch and arch.get("candidates")):
        return ""
    out = []
    w = out.append
    cands = arch["candidates"]
    w(f"<h2>Architecture: deepening opportunities ({len(cands)})</h2>")
    top = next((c for c in cands if c.get("id") == arch.get("top")), None)
    if top:
        w(f'<div class="card banner"><h3>Top recommendation: {e(top.get("id"))} {e(top.get("title"))}</h3>'
          f'<p>{e(arch.get("why"))}</p></div>')
    for c in cands:
        strength = str(c.get("strength") or "")
        cls = strength.split(" ")[0] if strength else ""
        w(f'<div class="card"><div class="row"><h3>{e(c.get("title"))}</h3><span>'
          f'<span class="pill {e(cls)}">{e(strength)}</span> <span class="tag">{e(c.get("category"))}</span> '
          f'<span class="mono mute">{e(c.get("id"))}</span></span></div>')
        if c.get("files"):
            w("".join(f'<div class="mono">{e(f)}</div>' for f in c["files"]))
        w(f'<p><b>Problem.</b> {e(c.get("problem"))}</p><p><b>Solution.</b> {e(c.get("solution"))}</p>')
        if c.get("before") or c.get("after"):
            w(f'<div class="ba"><div><h4>Before</h4>{items(c.get("before"))}</div>'
              f'<div><h4>After</h4>{items(c.get("after"))}</div></div>')
        if c.get("wins"):
            w(f'<p class="mute">Wins</p>{items(c["wins"])}')
        if c.get("evidence"):
            w(evidence_lines(c["evidence"]))
        if c.get("adr"):
            w(f'<p class="banner card">{e(c["adr"])}</p>')
        if c.get("issues"):
            w("<p>" + " ".join(f'<span class="tag mono">{e(i)}</span>' for i in c["issues"]) + "</p>")
        ctx = [("Kind", "refactor, no behaviour change"), ("Dependency category", c.get("category")),
               ("Problem", c.get("problem")), ("Solution", c.get("solution")),
               ("After", "; ".join(as_list(c.get("after"))))]
        w(task_block(c.get("id"), c.get("title"), c.get("task"), ctx) + "</div>")
    return "".join(out)


def render_product(a):
    prod = a.get("product") or {}
    out = []
    w = out.append
    if prod.get("gaps"):
        w(f'<h2>Functional gaps ({len(prod["gaps"])})</h2>')
        for g in prod["gaps"]:
            pr, ac = g.get("promise") or {}, g.get("actual") or {}
            where = f'{ac.get("file") or ""}{":" + str(ac.get("line")) if ac.get("line") else ""}'
            w(f'<div class="card"><div class="row"><h3>{e(g.get("title"))}</h3><span class="mono mute">{e(g.get("id"))}</span></div>'
              f'<dl class="kv"><dt>Promised</dt><dd>{e(pr.get("text"))} <span class="mono mute">{e(pr.get("source"))}</span></dd>'
              f'<dt>Actual</dt><dd><span class="mono">{e(where)}</span> {e(ac.get("note"))}</dd>'
              f'<dt>Blocks</dt><dd>{e(g.get("who"))}</dd></dl>'
              + ("<p>" + " ".join(f'<span class="tag mono">{e(i)}</span>' for i in g.get("issues", [])) + "</p>" if g.get("issues") else ""))
            ctx = [("Promised", f'{pr.get("text") or ""} ({pr.get("source") or ""})'), ("Actual", f'{where} {ac.get("note") or ""}')]
            w(task_block(g.get("id"), g.get("title"), g.get("task"), ctx) + "</div>")
    if prod.get("features"):
        w(f'<h2>Recommended features ({len(prod["features"])})</h2>')
        order = {"Now": 0, "Next": 1, "Later": 2}
        for f in sorted(prod["features"], key=lambda x: (order.get(x.get("horizon"), 9), x.get("id", ""))):
            facts = [("User", f.get("user")), ("Job", f.get("job")), ("Builds on", f.get("builds_on")),
                     ("Measure", f.get("measure")), ("Size", f.get("size")), ("Basis", f.get("basis")),
                     ("After", ", ".join(as_list(f.get("depends_on"))))]
            w(f'<div class="card"><div class="row"><h3>{e(f.get("title"))}</h3><span>'
              f'<span class="pill {e(f.get("horizon"))}">{e(f.get("horizon"))}</span> '
              f'<span class="mono mute">{e(f.get("id"))}</span></span></div>'
              '<dl class="kv">' + "".join(f"<dt>{k}</dt><dd>{e(v)}</dd>" for k, v in facts if v) + "</dl>")
            if f.get("sources"):
                w("<ul>" + "".join(f'<li><a href="{e(s.get("url"))}">{e(s.get("title") or s.get("url"))}</a></li>'
                                   for s in f["sources"] if str(s.get("url", "")).startswith("http")) + "</ul>")
            ctx = [("User", f.get("user")), ("Job", f.get("job")), ("Builds on", f.get("builds_on")), ("Measure", f.get("measure"))]
            w(task_block(f.get("id"), f.get("title"), f.get("task"), ctx) + "</div>")
    return "".join(out)


def render_research(a):
    rs = a.get("research")
    if not rs:
        return ""
    out = []
    w = out.append
    w("<h2>Market and competitors</h2>")
    if rs.get("competitors"):
        w('<div class="card"><table><tr><th>Competitor</th><th>Summary</th></tr>' + "".join(
            f'<tr><td>{("<a href=" + chr(34) + e(c.get("url")) + chr(34) + ">" + e(c.get("name")) + "</a>") if str(c.get("url", "")).startswith("http") else e(c.get("name"))}</td>'
            f'<td>{e(c.get("summary"))}</td></tr>' for c in rs["competitors"]) + "</table></div>")
    w('<div class="grid">')
    if rs.get("they_have"):
        w('<div class="card"><h3>They have, we do not</h3><ul>' + "".join(
            f'<li><b>{e(x.get("feature"))}</b> <span class="mute">{e(", ".join(x.get("who", [])))}</span><br>{e(x.get("note"))}</li>'
            for x in rs["they_have"]) + "</ul></div>")
    if rs.get("we_have"):
        w('<div class="card"><h3>We have, they do not</h3><ul>' + "".join(
            f'<li><b>{e(x.get("feature"))}</b><br>{e(x.get("note"))}</li>' for x in rs["we_have"]) + "</ul></div>")
    if rs.get("gaps"):
        w('<div class="card"><h3>Gaps to fill</h3>' + items(rs["gaps"]) + "</div>")
    if rs.get("moats"):
        w('<div class="card"><h3>Moat opportunities</h3>' + items(rs["moats"]) + "</div>")
    w("</div>")
    if rs.get("sources"):
        w('<div class="card"><h3>Sources</h3><ul>' + "".join(
            f'<li><a href="{e(s.get("url"))}">{e(s.get("title") or s.get("url"))}</a></li>'
            for s in rs["sources"] if str(s.get("url", "")).startswith("http")) + "</ul></div>")
    return "".join(out)


def render_roadmap(a):
    rm = a.get("roadmap")
    if not rm:
        return ""
    out = []
    w = out.append
    w(f'<h2>Roadmap to {e(rm.get("target", 10))}/10</h2>')
    for ph in rm.get("phases", []):
        w(f'<div class="card"><div class="row"><h3>{e(ph.get("title"))}</h3>'
          f'<span class="mute">expected score {e(fmt(ph.get("expected_score")))}</span></div><p>{e(ph.get("goal"))}</p>')
        w("<table><tr><th>PR</th><th>Change</th><th>Closes</th><th>Model</th><th>Effort</th></tr>")
        for pr in ph.get("prs", []):
            acc = items(pr.get("acceptance"))
            dep = f'<div class="mute">after {e(", ".join(pr["depends_on"]))}</div>' if pr.get("depends_on") else ""
            w(f'<tr><td class="mono">{e(pr.get("id"))}</td><td><b>{e(pr.get("title"))}</b>{dep}{acc}</td>'
              f'<td class="mono">{e(", ".join(pr.get("closes", [])))}</td><td>{e(pr.get("model"))}</td><td>{e(pr.get("effort"))}</td></tr>')
        w("</table></div>")
    if rm.get("ceiling"):
        w(f'<div class="card banner">{e(rm["ceiling"])}</div>')
    return "".join(out)


def render_method(a):
    method = a.get("method", {})
    return (
        "<h2>Method</h2><div class='card'>"
        f'<dl class="kv"><dt>Graph</dt><dd>{e(method.get("graph"))}</dd></dl>'
        + items(method.get("notes")) + "</div>"
    )


def render(a, prev):
    repo = a.get("repo", {})
    issues = _sorted_issues(a)
    counts = {p: sum(1 for i in issues if i.get("priority") == p) for p in PRI}
    body = "".join((
        render_header(a, prev, issues, counts),
        render_journeys(a),
        render_findings(a),
        render_scores(a, prev),
        render_agent(a),
        render_strengths(a),
        render_issues(issues, counts),
        render_architecture(a),
        render_product(a),
        render_research(a),
        render_roadmap(a),
        render_method(a),
    ))
    title = f'{repo.get("name") or "Repo"} audit'
    return ("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{e(title)}</title><style>{CSS}</style><main>{body}</main><script>{JS}</script></html>")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("audit")
    ap.add_argument("--out", required=True)
    ap.add_argument("--previous")
    args = ap.parse_args()
    with open(args.audit, encoding="utf-8") as f:
        a = json.load(f)
    if a.get("schema") != "repo-audit/v1":
        print(f"unsupported schema: {a.get('schema')!r}; expected 'repo-audit/v1'", file=sys.stderr)
        return 2
    prev = None
    if args.previous:
        with open(args.previous, encoding="utf-8") as f:
            prev = json.load(f)
    rendered = render(a, prev)
    out_path = os.path.abspath(args.out)
    out_dir = os.path.dirname(out_path) or "."
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=out_dir,
            prefix=".render_report.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(rendered)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, out_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    print(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
