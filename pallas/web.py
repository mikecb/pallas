"""The web view (STACK 10): where a person reads a document, accepts it, and
commits the actions only a person may take. It also serves the feeds.

People sign in through the company's identity provider. Approving needs a
sign-in made in the last few minutes, and the page shows exactly what is
being approved before it is. The sign-in mechanics are Aletheia's."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime

from jinja2 import DictLoader, Environment, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from . import commonfeed, httpsafe, oscalexport
from .auth import AuthError, OidcSettings, OidcVerifier
from .authority import FEED_READERS, GOVERNANCE, roles
from .model import PallasError, Principal
from .proposalsvc import GROUP_NAMES
from .service import Service

SESSION_COOKIE, LOGIN_COOKIE = "pallas_session", "pallas_login"
SESSION_SECONDS = 8 * 3600
# Approving needs a sign-in no older than this.
FRESH_SECONDS = 15 * 60

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

CSS = """
:root { --bg:#fbfbfa; --fg:#1c1c1a; --muted:#6b6b66; --line:#dddcd6; --card:#fff;
  --ok:#1d6b3a; --warn:#8a5a00; --bad:#a3231c; --accent:#1f4f8f; }
@media (prefers-color-scheme: dark) { :root { --bg:#161615; --fg:#ecebe6; --muted:#a09f98;
  --line:#34342f; --card:#1e1e1c; --ok:#6cc08a; --warn:#e0b25a; --bad:#f08a80; --accent:#8ab4f0; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
  font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif; }
header, main { max-width:52rem; margin:0 auto; padding:1rem; }
header { display:flex; gap:1rem; align-items:baseline; flex-wrap:wrap; border-bottom:1px solid var(--line); }
header a { color:var(--fg); text-decoration:none; } header .who { margin-left:auto; color:var(--muted); }
h1 { font-size:1.4rem; margin:.2rem 0 1rem; } h2 { font-size:1.05rem; margin:1.6rem 0 .5rem; }
a { color:var(--accent); } .muted { color:var(--muted); }
table { width:100%; border-collapse:collapse; } th, td { text-align:left; padding:.4rem .5rem;
  border-bottom:1px solid var(--line); vertical-align:top; } th { color:var(--muted); font-weight:500; }
.card { background:var(--card); border:1px solid var(--line); border-radius:.5rem; padding:1rem; margin:0 0 1rem; }
.card > :first-child { margin-top:0; } .card > :last-child { margin-bottom:0; }
.note { border-left:3px solid var(--warn); padding:.5rem .75rem; background:var(--card); margin:0 0 1rem; }
.wrap { overflow-x:auto; } form.inline { display:inline; }
button { font:inherit; padding:.45rem .9rem; border-radius:.4rem; border:1px solid var(--line);
  background:var(--card); color:var(--fg); cursor:pointer; }
button.primary { background:var(--accent); color:#fff; border-color:var(--accent); }
a.button { display:inline-block; padding:.45rem .9rem; border-radius:.4rem; background:var(--accent);
  color:#fff; text-decoration:none; }
.added { color:var(--ok); } .removed { color:var(--bad); text-decoration:line-through; }
.doc { overflow-wrap:anywhere; } .doc h1 { font-size:1.25rem; } .doc h2 { font-size:1.05rem; }
ul.plain { list-style:none; padding:0; margin:0; } ul.plain li { padding:.35rem 0; border-bottom:1px solid var(--line); }
h3 { font-size:.95rem; margin:.8rem 0 .3rem; color:var(--muted); font-weight:600; }
.pair { display:grid; grid-template-columns:1fr 1fr; gap:1rem; }
@media (max-width:44rem) { .pair { grid-template-columns:1fr; } }
.quote { white-space:pre-line; border-left:3px solid var(--line); padding:.1rem 0 .1rem .7rem; margin:.4rem 0;
  overflow-wrap:anywhere; }
textarea { font:inherit; width:100%; padding:.4rem; border:1px solid var(--line); border-radius:.4rem;
  background:var(--card); color:var(--fg); }
.kinds a { margin-right:.9rem; } .kinds a.here { color:var(--fg); font-weight:600; text-decoration:none; }
label.pick { display:block; color:var(--muted); font-size:.9rem; margin-bottom:.3rem; }
details summary { cursor:pointer; color:var(--accent); }
"""

TEMPLATES = {
    "base.html": """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} · Pallas</title><link rel="stylesheet" href="/static/app.css"></head><body>
<header><a href="/"><strong>Pallas</strong></a>{% if not guest %}<a href="/documents">Documents</a>
<a href="/proposals">Proposals</a><a href="/approvals">Approvals</a><a href="/tiers">Tiers</a><a href="/audits">Audits</a>{% endif %}
{% if who %}<span class="who">{{ who }} · <a href="/logout">Sign out</a></span>{% endif %}</header>
<main>{% if flash %}<p class="note">{{ flash }}</p>{% endif %}{% block main %}{% endblock %}</main>
</body></html>""",
    "message.html": """{% extends "base.html" %}{% from "macros.html" import again %}
{% block main %}<h1>{{ title }}</h1>
<p>{{ message }}</p>{% if sign_in_again %}<p>{{ again(none, sign_in_again) }}</p>{% endif %}{% endblock %}""",
    # In place of a button that needs a fresh sign-in, when the session's is
    # older. A link, not a form: the content security policy's form-action
    # stops a form's submission being redirected to the provider (STACK 15).
    "macros.html": """{% macro again(verb, next="/approvals") -%}
<a class="button" href="/login?fresh=1&amp;next={{ next|urlencode }}">Sign in again{% if verb %} to {{ verb }}{% endif %}</a>
{%- endmacro %}
{% macro at_stake(risk) -%}
<p><strong>At stake at this third party, says Aletheia:</strong> {% if not risk.known %}nothing is known: Aletheia has sent no record of it.{% else -%}
{% if risk.active_risks == 0 %}no active risk reaches it{% else %}what rides on it and on the systems it serves is {{ risk.band or "unbudgeted" }}{% if risk.active_risks is defined %}; {{ risk.active_risks }} active risks reach it{% if risk.named is defined %} ({{ risk.named }} name it, {{ risk.through_systems }} through systems that depend on it{% if risk.through_subsidiaries %}, {{ risk.through_subsidiaries }} through third parties that belong to it{% endif %}){% endif %}{% endif %}{% endif %}{% if risk.breach_open %}; a breach is open on their scopes{% endif %}.
{%- if risk.figures %} Expected loss {{ "{:,.0f}".format(risk.figures.expected_loss or 0) }} {{ risk.figures.currency }} a year{% if risk.figures.expected_shortfall_95 %}, expected shortfall at 95% {{ "{:,.0f}".format(risk.figures.expected_shortfall_95) }}{% endif %}.{% endif %}{% endif %}{% if risk.stale %} <span class="muted">(not read from Aletheia lately)</span>{% endif %}
<span class="muted">It is what rides on the third party, not a share of blame, and changes nothing here.</span></p>
{%- endmacro %}""",
    "guest.html": """{% extends "base.html" %}{% block main %}<h1>Your audits</h1>
<p>An audit is read through Pallas's tools, or downloaded here as one file. Nothing else on
these pages is for an auditor.</p>
{% if audits %}<ul class="plain">{% for a in audits %}<li>{{ a.name }}
 <span class="muted">{{ a.period_from }} to {{ a.period_to }}</span>
 <a href="/audits/{{ a.audit_id }}/package">Download the package</a></li>{% endfor %}</ul>
{% else %}<p class="muted">No audit is open to you.</p>{% endif %}{% endblock %}""",
    "home.html": """{% extends "base.html" %}{% block main %}<h1>Waiting on you</h1>
{% if not w.count %}<p class="muted">Nothing is waiting on you.</p>{% endif %}
{% if w.documents_to_accept %}<h2>To read and accept</h2><ul class="plain">
{% for d in w.documents_to_accept %}<li><a href="/documents/{{ d.document_id }}">{{ d.title }}</a>
 <span class="muted">version {{ d.version }}, asked since {{ d.asked_since }}</span></li>{% endfor %}</ul>{% endif %}
{% if w.approvals_to_commit %}<h2>To approve in person</h2>
<p><a href="/approvals">{{ w.approvals_to_commit|length }} waiting</a>.</p>{% endif %}
{% if w.entity_changes_to_commit %}<h2>Legal entities: to commit in person</h2>
<p><a href="/approvals">{{ w.entity_changes_to_commit|length }} waiting</a>.</p>{% endif %}
{% if w.exception_decisions_to_commit %}<h2>Exceptions: to commit in person</h2>
<p><a href="/approvals">{{ w.exception_decisions_to_commit|length }} waiting</a>.</p>{% endif %}
{% if w.audits_to_open %}<h2>Audits: to open in person</h2>
<p><a href="/approvals">{{ w.audits_to_open|length }} waiting</a>.</p>{% endif %}
{% if w.proposals_to_decide %}<h2>Proposals to decide</h2>
<p><a href="/proposals">{{ w.proposals_to_decide|length }} waiting</a>:
{% for g, n in proposal_groups %}<a href="/proposals?kind={{ g }}">{{ n }} in {{ group_names[g]|lower }}</a>{% if not loop.last %}, {% endif %}{% endfor %}.</p>{% endif %}
{% if w.evidence_requests_to_answer %}<h2>Evidence an auditor asked for</h2><ul class="plain">
{% for e in w.evidence_requests_to_answer %}<li>{{ e.request }}
 <span class="muted">{{ e.system_name or e.system_id }}{% if e.sub_control_id %}, {{ e.sub_control_id }}{% else %}, {{ e.common_control_id }}{% endif %}</span>
{% if e.draft_answer %}<br><span class="muted">Pallas holds {{ {"fully": "all of it", "in_part": "part of it", "not": "none of it"}[e.draft_answer.answers] }}:</span> {{ e.draft_answer.note }}{% endif %}</li>{% endfor %}</ul>
<p class="muted">You or your agent answer these through the tool interface, with where the evidence is held,
or with the reference drafted from what Pallas holds. Each audit's requests are counted under
<a href="/audits">Audits</a>.</p>{% endif %}
{% if w.adoptions_to_commit %}<h2>Sources to adopt: to commit in person</h2>
<p><a href="/approvals">{{ w.adoptions_to_commit|length }} waiting</a>.</p>{% endif %}
{% if w.role_grants_to_commit %}<h2>Roles to give: to commit in person</h2>
<p><a href="/approvals">{{ w.role_grants_to_commit|length }} waiting</a>.</p>{% endif %}
{% if w.tier_wording_to_commit %}<h2>Tiers' wording: to commit in person</h2>
<p><a href="/approvals">{{ w.tier_wording_to_commit|length }} waiting</a>.</p>{% endif %}
{% if w.indexed_documents_to_look_at %}<h2>Procedures and guidelines to look at</h2><ul class="plain">
{% for d in w.indexed_documents_to_look_at %}<li><a href="/documents/{{ d.document_id }}">{{ d.title }}</a>
 <span class="muted">{{ {"missing": "missing from where it is kept", "does_not_match": "does not match the standard above it", "cannot_tell": "cannot be compared with the standard above it"}[d.why] }} since {{ d.since }}{% if d.statements %}: {{ d.statements|join(", ") }}{% endif %}</span>
{% if d.note %}<br>{{ d.note }}{% endif %}</li>{% endfor %}</ul>
<p class="muted">Each links to the document. Record a review once you have looked; you or your agent do
that through the tool interface.</p>{% endif %}
{% if w.reviews_due %}<h2>Reviews due</h2><ul class="plain">
{% for d in w.reviews_due %}<li><a href="/documents/{{ d.document_id }}">{{ d.title }}</a>
 <span class="muted">due {{ d.due }}</span></li>{% endfor %}</ul>
<p class="muted">Each links to the document. You or your agent record the outcome through the tool interface.</p>{% endif %}
{% endblock %}""",
    # Proposals, each with what is needed to decide it (STACK 27). Deciding one
    # is not human-only, so it needs no fresh sign-in.
    "proposal_parts.html": """{% macro effect(e) -%}
<h3>If accepted</h3>{% if not e.worked_out %}<p>{{ e.why }}</p>
{% elif e.systems %}<p>{{ e.systems_affected }} system{{ "s" if e.systems_affected != 1 }} change{{ "" if e.systems_affected != 1 else "s" }}:
{% if e.gained %}<span class="added">{{ e.gained }} expected controls gained</span>{% endif %}
{% if e.lost %}<span class="removed">{{ e.lost }} lost</span>{% endif %}
{% if e.changed %}{{ e.changed }} changed{% endif %}</p>
<ul>{% for s in e.systems[:20] %}<li>{{ s.name or s.system_id }}{% if s.gained or s.lost or s.changed %}:{% endif %}
{% if s.gained %}<span class="added">{{ s.gained }} gained</span>{% endif %} {% if s.lost %}<span class="removed">{{ s.lost }} lost</span>{% endif %}
{% if s.changed %}{{ s.changed }} changed{% endif %}
{% for x in s.scoping %}<br><span class="muted">{{ x.title }}:</span> {% if x.before %}<span class="removed">{{ x.before }}</span> {% endif %}<span class="added">{{ x.after }}</span>{% endfor %}</li>{% endfor %}</ul>
{% if e.systems|length > 20 %}<p class="muted">And {{ e.systems|length - 20 }} more systems.</p>{% endif %}
{% else %}<p>No system's expected controls or scoping change.{% for w in e.why_none %} {{ w }}{% endfor %}</p>{% endif %}
{%- endmacro %}
{% macro control(c) -%}
{% if c.missing %}<p class="note">{{ c.id }} is no longer there.</p>{% else %}
<p><strong>{{ c.name }}</strong> <span class="muted">{{ c.id }}{% if c.family %} · {{ c.family }}{% endif %}</span></p>
{% if c.objective %}<p class="quote">{{ c.objective }}</p>{% endif %}
<p class="muted">{% if c.new %}New, and inactive until it is activated.{% elif c.active %}Active, owned by {{ c.owner }}.{% else %}Not active{% if c.owner %}; owner {{ c.owner }}{% endif %}.{% endif %}</p>
{% if c.sub_controls %}<p>Sub-controls:</p><ul>{% for x in c.sub_controls %}<li>{{ x.statement }} <span class="muted">{{ x.type }}{% if x.relevant_kinds %}, for {{ x.relevant_kinds|join(", ") }}{% endif %}{% if x.named %}; named by this mapping{% endif %}</span></li>{% endfor %}</ul>
{% elif not c.new %}<p class="muted">It has no sub-controls yet.</p>{% endif %}{% endif %}
{%- endmacro %}
{% macro item(f) -%}
{% if f.missing %}<p class="note">{{ f.id }} is no longer there.</p>
{% elif f.kind == "statement" %}<p><strong>{{ f.ref }}</strong> <span class="muted">in {{ f.document }}</span></p>
<p class="quote">{{ f.untrusted_text }}</p>
{% else %}<p><strong>{{ f.source }} {{ f.ref }}</strong>{% if f.title %} {{ f.title }}{% endif %}</p>
{% if f.parent %}<p class="muted">Under {{ f.parent.ref }}{% if f.parent.title %} {{ f.parent.title }}{% endif %}.</p>{% endif %}
{% if f.withdrawn %}<p class="note">The publisher has withdrawn it.</p>{% endif %}
{% if f.text_withheld %}<p class="muted">The publisher's licence does not let Pallas keep its text.</p>
{% elif f.untrusted_text %}<p class="quote">{{ f.untrusted_text }}</p>{% endif %}
{% if f.untrusted_guidance %}<details><summary>The publisher's guidance</summary><p class="quote">{{ f.untrusted_guidance }}</p></details>{% endif %}
{% if f.untrusted_notes %}<details><summary>The publisher's notes</summary><p class="quote">{{ f.untrusted_notes }}</p></details>{% endif %}
<p class="muted">{{ f.source }} is {% if f.source_adopted %}adopted{% else %}not adopted{% endif %}.</p>{% endif %}
{%- endmacro %}
{% macro changes(d) -%}
{% if d.text_withheld %}<p class="muted">The text of this draft is shown only to whoever proposed it, whoever decides it, and the governance function.</p>
{% else %}{% if d.changes %}<p>Against {{ d.against }}: {{ d.changes.added|length }} added, {{ d.changes.changed|length }} changed, {{ d.changes.removed|length }} removed, {{ d.changes.unchanged }} unchanged.</p>
<ul>{% for c in d.changes.added %}<li class="added">Added: {{ c.text }}</li>{% endfor %}
{% for c in d.changes.changed %}<li>Changed: <span class="removed">{{ c.before }}</span> <span class="added">{{ c.after }}</span></li>{% endfor %}
{% for c in d.changes.removed %}<li class="removed">Removed: {{ c.text }}</li>{% endfor %}</ul>
<details><summary>All {{ d.statements|length }} statements of the proposed draft</summary>{% else %}<h3>Statements</h3>{% endif %}
{% if d.statements %}<ul>{% for x in d.statements %}<li>{{ x.text }}</li>{% endfor %}</ul>{% else %}<p class="muted">It has no statements yet.</p>{% endif %}
{% if d.changes %}</details>{% endif %}{% endif %}
{%- endmacro %}
{% macro preview(t) -%}
{{ t.in_scope }} in scope, {{ t.out_of_scope }} out of scope, {{ t.unknown }} unknown{% if t.unknown_for_want_of %} (for want of {% for a, n in t.unknown_for_want_of.items() %}{{ a }}{% if not loop.last %}, {% endif %}{% endfor %}){% endif %}{% if t.provisional %}; {{ t.provisional }} rest on what the catalog inferred{% endif %}
{%- endmacro %}""",
    "proposals.html": """{% extends "base.html" %}
{% from "proposal_parts.html" import effect, control, item, changes, preview %}{% block main %}<h1>Proposals</h1>
<p class="muted">Changes proposed by agents and people, for you to accept or reject. Accepting one makes the change
at once; rejecting it changes nothing. A reason is kept with each decision.</p>
{% if total %}<p class="kinds"><a href="/proposals"{% if not group %} class="here"{% endif %}>All {{ total }}</a>
{% for g, n in counts %}<a href="/proposals?kind={{ g }}"{% if g == group %} class="here"{% endif %}>{{ names[g] }} {{ n }}</a>{% endfor %}</p>{% endif %}
{% if not proposals %}<p>Nothing is waiting for you to decide.</p>{% else %}
<div class="card"><form id="bulk" method="post" action="/proposals"><input type="hidden" name="csrf" value="{{ csrf }}">
<input type="hidden" name="back" value="{{ back }}">
{% for p in proposals %}<input type="hidden" name="shown" value="{{ p.id }}">{% endfor %}
<p><strong>Decide several at once.</strong> Tick the ones below, or take all {{ proposals|length }} shown.</p>
<p><label>Why, for all of them <span class="muted">(optional)</span><br><textarea name="rationale" rows="2"></textarea></label></p>
<p><button class="primary" name="decision" value="accept">Accept ticked</button>
<button name="decision" value="reject">Reject ticked</button>
<button name="decision" value="accept_all">Accept all {{ proposals|length }} shown</button></p></form></div>
{% for g in names if g in shown_groups %}<h2>{{ names[g] }}</h2>
{% for p in proposals if p.group == g %}{% set s = p.shows %}<div class="card" id="proposal-{{ p.id }}">
<label class="pick"><input type="checkbox" name="ids" value="{{ p.id }}" form="bulk"> Tick to decide with others</label>
{% if p.change.type in ("set_mapping", "remove_mapping") and not s.gone %}
<h2>{% if p.change.type == "remove_mapping" %}Remove the mapping of{% else %}Map{% endif %} {{ s.from.ref or s.from.id }} to {{ s.control.name or s.control.id }}</h2>
<div class="pair"><section><h3>{% if s.from.kind == "statement" %}Statement{% else %}Requirement{% endif %}</h3>{{ item(s.from) }}</section>
<section><h3>Common control</h3>{{ control(s.control) }}</section></div>
<h3>Relationship</h3><p><strong>{{ s.relationship.name|capitalize }}</strong>: {{ s.relationship.means }}.
{% if s.confidence is not none %}<span class="muted">Confidence {{ (s.confidence * 100)|round|int }}%.</span>{% endif %}</p>
<h3>Already mapped from {{ s.from.ref or s.from.id }}</h3>
{% if s.already_mapped %}<ul>{% for m in s.already_mapped %}<li>{{ m.relationship.name|capitalize }} {{ m.name or m.common_control_id }} <span class="muted">{{ m.common_control_id }}{% if not m.active %}, not active{% endif %}; {{ m.origin }}</span>
{% if m.this_one %}<strong>{% if p.change.type == "remove_mapping" %}This is the mapping to remove.{% else %}Accepting replaces this.{% endif %}</strong>{% endif %}</li>{% endfor %}</ul>
{% else %}<p class="muted">Nothing yet.</p>{% endif %}
{% if s.also_proposed %}<p class="muted">Also proposed for it: {% for o in s.also_proposed %}<a href="#proposal-{{ o.proposal_id }}">{{ o.relationship }} {{ o.common_control_id }}</a>{% if not loop.last %}, {% endif %}{% endfor %}.</p>{% endif %}
{% elif p.change.type in ("set_mapping", "remove_mapping") %}<h2>{{ p.summary }}</h2><p class="note">The mapping is no longer there.</p>
{% elif p.change.type == "scoping_rule" %}
<h2>{% if s.retire %}Retire a scoping rule for{% elif s.before_in_words %}Change a scoping rule for{% else %}A scoping rule for{% endif %} {{ s.target.title }}</h2>
{% if s.retire %}<p>The rule says {{ s.target.title }} applies where <strong>{{ s.before_in_words }}</strong>. Retiring it means it no longer decides anything.</p>
{% else %}<p>{{ s.target.title }} applies where <strong>{{ s.in_words }}</strong>.</p>
{% if s.before_in_words %}<p class="muted">Now it applies where {{ s.before_in_words }}.</p>{% endif %}{% endif %}
<p class="muted">{% if s.target.kind == "source" %}{% if s.target.adopted %}{{ s.target.adopted }} is adopted.{% else %}No version of it is adopted yet.{% endif %}{% else %}{% if s.target.in_force %}The document is in force.{% else %}The document is not in force yet.{% endif %}{% endif %}
 Rule {{ s.rule_id }}.</p>
{% if s.today %}<p>Over the active systems today, the rule gives: {{ preview(s.today) }}.</p>{% endif %}
{% if s.today_before %}<p class="muted">As it stands: {{ preview(s.today_before) }}.</p>{% endif %}
{% elif p.change.type == "scoping_decision" %}
<h2>{% if s.in_scope is none %}Withdraw the decision on {{ s.target.title }} for {{ s.system.name or s.system.id }}{% else %}{{ s.target.title }} {% if s.in_scope %}applies{% else %}does not apply{% endif %} to {{ s.system.name or s.system.id }}{% endif %}</h2>
<p class="muted">A decision for one system, in place of the rules. System {{ s.system.id }}.{% if s.before is not none %} It is now decided that it {% if s.before %}applies{% else %}does not apply{% endif %}.{% endif %}</p>
{% if s.untrusted_reasoning and s.untrusted_reasoning != p.rationale %}<h3>Reasoning, as readers will see it</h3><p class="quote">{{ s.untrusted_reasoning }}</p>{% endif %}
{% elif p.change.type == "link_entity" %}
<h2>{{ s.entity.name or s.entity.id }} operates {{ s.system.name or s.system.id }}</h2>
<p class="muted">{{ s.entity.id }}, {{ s.system.id }}.{% if s.replaces %} In place of {{ s.replaces.name or s.replaces.id }}.{% endif %}</p>
{% if s.untrusted_evidence %}<h3>Evidence</h3><p class="quote">{{ s.untrusted_evidence }}</p>{% endif %}
{% elif p.change.type == "link_third_party" %}
<h2>{{ s.system.name or s.system.id }} {% if s.end %}no longer depends{% else %}depends{% endif %} on {{ s.entity.name or s.entity.id }}</h2>
<p class="muted">{{ s.entity.id }}, a third party · {{ s.system.id }}.{% if s.replaces %} Until now for: {{ s.replaces }}.{% endif %}</p>
{% if s.untrusted_service and not s.end %}<h3>What it provides</h3><p class="quote">{{ s.untrusted_service }}</p>{% endif %}
{% if s.untrusted_evidence %}<h3>Evidence</h3><p class="quote">{{ s.untrusted_evidence }}</p>{% endif %}
{% elif p.group == "document" %}
<h2>{% if s.document.new %}Start the {{ s.document.kind }} “{{ s.document.title }}”{% else %}Change the draft of “{{ s.document.title }}”{% endif %}</h2>
<p class="muted">{{ s.document.kind|capitalize }}{% if s.document.key %} {{ s.document.key }}{% endif %} · owner {{ s.document.owner }} · approver {{ s.document.approver }}
{% if s.document.parent %} · under {{ s.document.parent }}{% endif %}{% if s.document.audience %} · for {{ s.document.audience }}{% endif %}
{% if s.document.review_interval_days %} · reviewed every {{ s.document.review_interval_days }} days{% endif %}
{% if s.document.version %} · version {{ s.document.version }} in force{% endif %}</p>
{% for m in s.meta %}<p>Also sets {{ m.name }} to {{ m.value }}.</p>{% endfor %}
{{ changes(s.draft) }}
<p class="muted">Accepting this changes the draft only. Nothing is in force until the approver approves a version.</p>
{% elif p.group == "control" %}<h2>{{ p.summary }}</h2>
<div class="pair"><section><h3>Common control</h3>{{ control(s.control) }}</section>
<section>{% if s.sub_control %}<h3>Sub-control</h3><p class="quote">{{ s.sub_control.statement }}</p>
<p class="muted">{{ s.sub_control.type }}{% if s.sub_control.relevant_kinds %}, for {{ s.sub_control.relevant_kinds|join(", ") }}{% endif %} · {{ s.sub_control.id }}</p>{% endif %}
{% if s.sets %}<h3>Changes</h3><ul>{% for x in s.sets %}<li>{{ x.name|replace("_", " ") }}: <span class="removed">{{ x.before }}</span> <span class="added">{{ x.after }}</span></li>{% endfor %}</ul>{% endif %}
{% if s.into %}<h3>Split into</h3><ul>{% for x in s.into %}<li>{{ x.statement }} <span class="muted">{{ x.type }}</span></li>{% endfor %}</ul>{% endif %}</section></div>
{% elif p.change.type == "add_requirements" %}<h2>Add {{ s.requirements|length }} requirements to {{ s.source }}</h2>
<p class="muted">Read from {% if s.section %}{{ s.section }}, {% endif %}pages {{ s.pages[0] }} to {{ s.pages[1] }}. Check them against the publisher's pages.</p>
<ul>{% for q in s.requirements %}<li><strong>{{ q.ref }}</strong>{% if q.title %} {{ q.title }}{% endif %} <span class="muted">{% if q.parent_ref %}under {{ q.parent_ref }}, {% endif %}page {{ q.page }}</span>
{% if q.untrusted_text %}<p class="quote">{{ q.untrusted_text }}</p>{% endif %}</li>{% endfor %}</ul>
{% else %}<h2>{{ p.summary }}</h2>
<ul>{% for f in s.fields %}<li>{{ f.name|capitalize }}: {{ f.value }}</li>{% endfor %}</ul>{% endif %}
<h3>Why it was proposed</h3><p class="quote">{{ p.rationale }}</p>
<p class="muted">Proposed by {{ s.proposer.id }}{% if s.proposer.job %}, in {{ s.proposer.job.role }} job {{ s.proposer.job.id }}{% if s.proposer.job.source %} on {{ s.proposer.job.source }}{% endif %}{% endif %}.
{% if p.confidence is not none and p.group != "mapping" %}Confidence {{ (p.confidence * 100)|round|int }}%. {% endif %}For {{ s.decides }} to decide.</p>
{% if s.proposer.job %}<details><summary>What the job was asked, and what it reported</summary>
<p>{{ s.proposer.job.question }} <span class="muted">({{ s.proposer.job.item_count }} item{{ "s" if s.proposer.job.item_count != 1 }} in it; {{ s.proposer.job.status }})</span></p>
{% if s.proposer.job.summary %}<p class="quote">{{ s.proposer.job.summary }}</p>{% else %}<p class="muted">It has not reported yet.</p>{% endif %}</details>{% endif %}
{{ effect(s.effect) }}
<form method="post" action="/proposals/{{ p.id }}"><input type="hidden" name="csrf" value="{{ csrf }}">
<input type="hidden" name="back" value="{{ back }}">
<p><label>Why <span class="muted">(optional)</span><br><textarea name="rationale" rows="2"></textarea></label></p>
<p><button class="primary" name="decision" value="accept">Accept</button>
<button name="decision" value="reject">Reject</button></p></form></div>{% endfor %}{% endfor %}{% endif %}{% endblock %}""",
    "documents.html": """{% extends "base.html" %}{% block main %}<h1>Documents</h1>
<div class="wrap"><table><tr><th>Document</th><th>Kind</th><th>State</th><th>Owner</th><th>Review</th></tr>
{% for d in documents %}<tr><td><a href="/documents/{{ d.id }}">{{ d.title }}</a></td><td>{{ d.kind }}</td>
<td>{{ d.state }}{% if d.version %} v{{ d.version }}{% endif %}</td><td>{{ d.owner }}</td>
<td>{{ d.next_review or "" }}</td></tr>{% else %}
<tr><td colspan="5" class="muted">There are no documents yet.</td></tr>{% endfor %}</table></div>{% endblock %}""",
    "document.html": """{% extends "base.html" %}{% block main %}<h1>{{ d.title }}</h1>
<p class="muted">{{ d.kind|capitalize }} · owner {{ d.owner }}{% if d.approver %} · approver {{ d.approver }}{% endif %}
{% if d.text %} · version {{ d.text.version }}, in force from {{ d.text.effective_from }}, approved by {{ d.text.approved_by }}{% endif %}
{% if d.next_review %} · next review {{ d.next_review }}{% endif %}</p>
{% if ask %}<div class="card"><p><strong>You are asked to accept version {{ ask.version }}.</strong>
{% if ask.last_accepted_version %}You accepted version {{ ask.last_accepted_version }}. Since then:{% endif %}</p>
{% if ask.last_accepted_version %}<ul>{% for c in ask.changed_since_then.changed %}<li>Changed: <span class="removed">{{ c.before }}</span> <span class="added">{{ c.after }}</span></li>{% endfor %}
{% for c in ask.changed_since_then.added %}<li class="added">Added: {{ c.text }}</li>{% endfor %}
{% for c in ask.changed_since_then.removed %}<li class="removed">Removed: {{ c.text }}</li>{% endfor %}</ul>{% endif %}
<form method="post" action="/documents/{{ d.id }}/accept"><input type="hidden" name="csrf" value="{{ csrf }}">
<input type="hidden" name="version" value="{{ ask.version }}">
<button class="primary">I have read and accept version {{ ask.version }}</button></form></div>{% endif %}
{% if d.state == "indexed" %}<p>This {{ d.kind }} is kept by its team. Pallas holds a reference to it:</p>
<p class="doc">{{ d.untrusted_location }}</p>
{% if d.last_read %}<p class="muted">{% if d.last_read.missing_since %}Not found there since {{ d.last_read.missing_since }}.
{% else %}Last read from {{ d.last_read.store }}{% if d.last_read.changed_at %}, as changed {{ d.last_read.changed_at[:10] }}{% endif %}; recorded {{ d.last_read.recorded_on }}.{% endif %}</p>{% endif %}
{% if d.conformance %}<div class="card"><p><strong>{{ {"matches": "Matches the standard above it", "does_not_match": "Does not match the standard above it", "cannot_tell": "Cannot be compared with the standard above it"}[d.conformance.outcome] }}</strong>
<span class="muted">(version {{ d.conformance.parent_version }}, found {{ d.conformance.found_on }} by {{ d.conformance.found_by }}{% if not d.conformance.open and d.conformance.outcome != "matches" %}; reviewed {{ d.conformance.closed_by_review }}{% endif %})</span></p>
<p>{{ d.conformance.note }}</p></div>{% endif %}
{% elif d.text %}<div class="card doc">{{ body }}</div>
{% else %}<p class="muted">Nothing is published yet.</p>{% endif %}
{% if d.has_draft %}<p class="muted">A draft of the next version is in progress.</p>{% endif %}{% endblock %}""",
    "tiers.html": """{% extends "base.html" %}{% from "macros.html" import again %}{% block main %}<h1>Criticality tiers</h1>
<p class="muted">A system's owner asserts its tier in Nomos, against this wording. Changing it
changes no system's tier: owners are asked to assert again against the new version.</p>
{% if not t.confirmed %}<p class="note">This is the starting wording. It is not published until the governance function confirms it.</p>{% endif %}
<div class="wrap"><table><tr><th>Tier</th><th>A system is in this tier if</th><th>Version</th><th>From</th></tr>
{% for x in t.tiers %}<tr><td>{{ x.tier }}</td><td>{{ x.definition }}</td><td>{{ x.version or "" }}</td>
<td>{{ x.effective_from or "" }}</td></tr>{% endfor %}</table></div>
<ul>{% for r in t.tiers[0].rules %}<li>{{ r }}</li>{% endfor %}</ul>
{% for x in t.pending %}<p class="muted">Confirmed to take effect on {{ x.effective_from }}: {{ x.tier }} version {{ x.version }}, "{{ x.definition }}"</p>{% endfor %}
{% if evidence and evidence.systems %}<h2>Systems whose outages point to another tier</h2>
<p class="muted">Says Aletheia, from what confirmed outages cost an hour since each owner last asserted the tier.
Nothing here changes a tier: the owner asserts it in Nomos. Several systems of one tier pointing the same way
say something of its wording.{% if evidence.stale %} (Not read from Aletheia lately.){% endif %}</p>
<div class="wrap"><table><tr><th>System</th><th>Asserted</th><th>Outages point to</th><th>Outages</th><th>Asserted on</th></tr>
{% for e in evidence.systems %}<tr><td>{{ e.name or e.system_id }} <span class="muted">{{ e.system_id }}</span></td><td>{{ e.asserted }}</td>
<td>{{ e.suggests }}</td><td>{{ e.outages if e.outages is not none else "" }}</td><td>{{ (e.since or "")[:10] }}</td></tr>{% endfor %}</table></div>{% endif %}
{% if governs %}<div class="card"><h2>{% if t.confirmed %}Change the wording{% else %}Confirm the wording{% endif %}</h2>
<p class="muted">This needs a sign-in from the last {{ fresh_minutes }} minutes.</p>
<form method="post" action="/tiers"><input type="hidden" name="csrf" value="{{ csrf }}">
{% for x in t.tiers %}<p><label>{{ x.tier }}<br><textarea name="{{ x.tier }}" rows="3" cols="80">{{ x.definition }}</textarea></label></p>{% endfor %}
<p><label>Rules across the tiers, one to a line<br><textarea name="rules" rows="3" cols="80">{{ t.tiers[0].rules|join("\n") }}</textarea></label></p>
<p><label>In force from <input type="date" name="effective_from"></label> <span class="muted">(today if left empty)</span></p>
<p><label>Why<br><input type="text" name="rationale" size="80" required></label></p>
<p>{% if fresh %}<button class="primary">{% if t.confirmed %}Change{% else %}Confirm{% endif %}</button>
{% else %}{{ again("change" if t.confirmed else "confirm", "/tiers") }}{% endif %}</p></form></div>{% endif %}
{% endblock %}""",
    "claim.html": """{% extends "base.html" %}{% from "macros.html" import again %}{% block main %}<h1>Set up Pallas</h1>
{% if open %}<p>Pallas has not been set up. Enter the setup code from the server's log (or its
<code>PALLAS_SETUP_CODE</code>) to become the first member of the governance function, as
{{ who }}. Everything else is granted from there.</p>
<form method="post" action="/claim"><input type="hidden" name="csrf" value="{{ csrf }}">
<p><label>Setup code <input type="text" name="code" size="30" autocomplete="off" required></label></p>
<p>{% if fresh %}<button class="primary">Set up</button>{% else %}{{ again("set up", "/claim") }}{% endif %}</p></form>
{% else %}<p>Pallas has been set up. Ask a member of the governance function for a role.</p>{% endif %}{% endblock %}""",
    "audits.html": """{% extends "base.html" %}{% from "macros.html" import again %}{% block main %}<h1>Audits</h1>
<div class="wrap"><table><tr><th>Audit</th><th>Period</th><th>Auditors</th><th>State</th><th>Evidence requests</th><th></th></tr>
{% for a in audits %}<tr><td>{{ a.name }}</td><td>{{ a.period_from }} to {{ a.period_to }}</td>
<td>{{ a.auditors|join(", ") }}</td><td>{{ a.state }}{% if a.opened_on %}, opened {{ a.opened_on }}{% endif %}{% if a.closed_on %}, closed {{ a.closed_on }}{% endif %}</td>
<td>{{ a.open_requests }} open, {{ a.answered_requests }} answered</td>
<td>{% if a.state in ("open", "closed") %}<a href="/audits/{{ a.audit_id }}/package">Download</a> {% endif %}
{% if governs and a.state == "open" %}{% if fresh %}<form class="inline" method="post" action="/audits/{{ a.audit_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="close">
<button>Close</button></form>{% else %}{{ again("close", "/audits") }}{% endif %}{% endif %}</td></tr>{% else %}
<tr><td colspan="6" class="muted">There are no audits you can read.</td></tr>{% endfor %}</table></div>
<p class="muted">An audit's package is read through the tool interface, or downloaded as one zip
file: each document in full, its lists as CSV, and the SHA-256 of every file. Closing an audit ends its
auditors' access, and needs a sign-in from the last {{ fresh_minutes }} minutes.</p>{% endblock %}""",
    "approvals.html": """{% extends "base.html" %}{% from "macros.html" import again, at_stake %}{% block main %}<h1>Approvals</h1>
<p class="muted">These take effect only when you approve them here, yourself. Approving or declining needs a
sign-in from the last {{ fresh_minutes }} minutes{% if not fresh %}: yours is older, so sign in again to
decide{% endif %}.</p>
{% if not approvals and not entity_changes and not adoptions and not exception_decisions and not audits and not role_grants and not tier_drafts %}<p>Nothing is waiting for you.</p>{% endif %}
{% for a in audits %}<div class="card" id="audit-{{ a.audit_id }}"><h2>Open an audit: {{ a.name }}</h2>
<p class="muted">Prepared by {{ a.drafted_by }}. {{ a.rationale }}</p>
<p><strong>Opening this gives {{ a.auditors|join(", ") }} read access, until it is closed,</strong> to the
documents in force from {{ a.period_from }} to {{ a.period_to }}, the scoping and expected controls of the systems below
under the sources below, the results read from Nomos for them, their exceptions, and acknowledgements.
They can ask the controls' owners for evidence.</p>
<p>Sources: {% for s in a.sources %}{{ s }}{% if not loop.last %}; {% endif %}{% endfor %}</p>
<p>Systems: {% for s in a.systems %}{{ s }}{% if not loop.last %}; {% endif %}{% endfor %}</p>
<p>{% if fresh %}<form class="inline" method="post" action="/audits/{{ a.audit_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="approve">
<button class="primary">Open the audit</button></form>
<form class="inline" method="post" action="/audits/{{ a.audit_id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% else %}{{ again("open the audit") }}{% endif %}</p></div>{% endfor %}
{% for d in exception_decisions %}<div class="card" id="exception-decision-{{ d.id }}">
<h2>{% if d.decision == "grant" %}Grant an exception{% elif d.decision == "shorten" %}Shorten an exception{% else %}Refuse an exception{% endif %} for {{ d.shows.system_id }}</h2>
<p class="muted">Asked by {{ d.shows.requested_by }}, for sub-control {{ d.shows.sub_control_id }}, until {{ d.shows.asked_until }}. Prepared by {{ d.drafted_by }}. {{ d.rationale }}</p>
<p><strong>Why:</strong> {{ d.shows.reason }}</p><p><strong>Done instead:</strong> {{ d.shows.instead }}</p>
{% if d.risk %}<p><strong>At stake, says Aletheia:</strong> {% if not d.risk.known %}nothing is known: no risk on Aletheia's register names {{ d.shows.system_id }} yet.{% else %}the system's exposure is {{ d.risk.band or "unbudgeted" }}{% if d.risk.band_if_failed %}, and would be {{ d.risk.band_if_failed }} if what meets this control failed{% endif %}{% if d.risk.met is false %}; no control on Aletheia's register meets it{% endif %}{% if d.risk.breach_open %}; a breach is open on its scopes{% endif %}.{% if d.risk.figures %} Expected loss {{ "{:,.0f}".format(d.risk.figures.expected_loss_if_failed or d.risk.figures.expected_loss or 0) }} {{ d.risk.figures.currency }} a year{% if d.risk.figures.change_if_failed %}, {{ "{:,.0f}".format(d.risk.figures.change_if_failed) }} more than now{% endif %}.{% endif %}{% endif %}{% if d.risk.stale %} <span class="muted">(not read from Aletheia lately)</span>{% endif %}</p>{% endif %}
{% if d.stale %}<p class="note">This can no longer be committed: the exception changed after it was prepared.</p>
{% elif d.decision == "refuse" %}<p><strong>Committing this refuses it.</strong> The control stays expected, with no exception.</p>
{% else %}<p><strong>Committing this excepts the control until {{ d.until }}.</strong> It stays expected, marked excepted, and lapses on its own after that day.</p>{% endif %}
<p>{% if not fresh %}{{ again("decline" if d.stale else "commit") }}
{% else %}{% if not d.stale %}<form class="inline" method="post" action="/exception-decisions/{{ d.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="approve">
<button class="primary">Commit</button></form> {% endif %}
<form class="inline" method="post" action="/exception-decisions/{{ d.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% endif %}</p></div>{% endfor %}
{% for a in adoptions %}<div class="card" id="adoption-{{ a.id }}">
<h2>{% if a.change.type == "adopt_source" %}Adopt {{ a.shows.source }}{% else %}New profile for {{ a.shows.source }}{% endif %}</h2>
<p class="muted">Prepared by {{ a.drafted_by }}. {{ a.rationale }}</p>
{% if a.stale %}<p class="note">This can no longer be committed: the source's adoption changed after it was prepared.</p>
{% else %}<p><strong>Committing this makes {{ a.shows.source }} binding from {{ a.shows.effective_from }}{% if a.shows.replaces %}, in place of {{ a.shows.replaces }}{% endif %}.</strong></p>
<p>{{ a.shows.requirements_selected }} of its {{ a.shows.requirements_in_source }} requirements are selected{% if a.shows.profile %}
 (selecting {{ a.shows.profile.include|join(", ") or "all" }}{% if a.shows.profile.exclude %}, leaving out {{ a.shows.profile.exclude|join(", ") }}{% endif %}){% endif %}.
 It applies to {{ a.shows.systems_in_scope }} systems.</p>
{% if a.shows.systems %}<p>Expected controls: {{ a.shows.effect.gained }} gained, {{ a.shows.effect.lost }} lost, across {{ a.shows.effect.systems_affected }} systems.</p>
<ul>{% for s in a.shows.systems[:20] %}<li>{{ s.name or s.system_id }}: {% if s.gained %}<span class="added">{{ s.gained }} gained</span>{% endif %} {% if s.lost %}<span class="removed">{{ s.lost }} lost</span>{% endif %}</li>{% endfor %}</ul>
{% else %}<p>No system's expected controls change.</p>{% endif %}{% endif %}
<p>{% if not fresh %}{{ again("decline" if a.stale else "commit") }}
{% else %}{% if not a.stale %}<form class="inline" method="post" action="/adoptions/{{ a.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="approve">
<button class="primary">Commit</button></form> {% endif %}
<form class="inline" method="post" action="/adoptions/{{ a.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% endif %}</p></div>{% endfor %}
{% for g in role_grants %}<div class="card" id="role-grant-{{ g.id }}">
<h2>Give {{ g.person }} the {{ g.role }} role</h2>
<p class="muted">Prepared by {{ g.drafted_by }}. {{ g.rationale }}</p>
{% if g.stale %}<p class="note">This can no longer be committed: {{ g.person }} already holds it.</p>
{% else %}<p><strong>Committing this gives {{ g.person }} the {{ g.role }} role.</strong>
Their roles become: {{ g.shows.roles_after|join(", ") }}{% if g.shows.roles_before %} (now {{ g.shows.roles_before|join(", ") }}){% endif %}.</p>{% endif %}
<p>{% if not fresh %}{{ again("decline" if g.stale else "commit") }}
{% else %}{% if not g.stale %}<form class="inline" method="post" action="/role-grants/{{ g.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="approve">
<button class="primary">Commit</button></form> {% endif %}
<form class="inline" method="post" action="/role-grants/{{ g.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% endif %}</p></div>{% endfor %}
{% for t in tier_drafts %}<div class="card" id="tiers-draft-{{ t.id }}">
<h2>Criticality tiers' wording, from {{ t.shows.effective_from }}</h2>
<p class="muted">Prepared by {{ t.drafted_by }}. {{ t.rationale }}</p>
{% if t.stale %}<p class="note">This can no longer be committed: the tiers changed after it was prepared.</p>
{% else %}<p><strong>Committing this makes the following the tiers' wording from {{ t.shows.effective_from }}.</strong>
No system's tier changes; owners are asked to assert again against it.</p>
<ul>{% for c in t.shows.tiers %}<li>{{ c.tier }} version {{ c.version }}:
 {% if c.before and c.before.definition != c.after.definition %}<span class="removed">{{ c.before.definition }}</span> {% endif %}<span class="added">{{ c.after.definition }}</span>
 {% if not c.before or c.before.rules != c.after.rules %}<br>Rules: {{ c.after.rules|join(" ") }}{% endif %}</li>{% endfor %}</ul>{% endif %}
<p>{% if not fresh %}{{ again("decline" if t.stale else "commit") }}
{% else %}{% if not t.stale %}<form class="inline" method="post" action="/tier-drafts/{{ t.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="approve">
<button class="primary">Commit</button></form> {% endif %}
<form class="inline" method="post" action="/tier-drafts/{{ t.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% endif %}</p></div>{% endfor %}
{% for c in entity_changes %}<div class="card" id="entity-change-{{ c.id }}">
<h2>{% if c.shows.kind == "third_party" %}{% if c.shows.new %}New third party: {{ c.shows.name.after }}{% else %}Third party: {{ c.shows.name.before }}{% endif %}{% else %}{% if c.shows.new %}New legal entity: {{ c.shows.name.after }}{% else %}Legal entity: {{ c.shows.name.before }}{% endif %}{% endif %}</h2>
<p class="muted">Prepared by {{ c.drafted_by }}. {{ c.rationale }}</p>
{% if c.stale %}<p class="note">This can no longer be committed: the entity changed after it was prepared.</p>
{% else %}<p><strong>Committing this makes the following true of {{ c.entity_id }}.</strong></p>
<ul>{% if not c.shows.new and c.shows.name.after != c.shows.name.before %}<li>Renamed to {{ c.shows.name.after }}</li>{% endif %}
{% if c.shows.parent_id.after != c.shows.parent_id.before %}<li>Its parent becomes {{ c.shows.parent_id.after }}</li>{% endif %}
{% if c.shows.ended %}<li>{% if c.shows.ended.after %}The relationship ends{% else %}The relationship resumes{% endif %}</li>{% endif %}
{% for f in c.shows.facts %}<li>{{ f.fact|replace("_", " ") }}:
 {% if f.before is not none %}<span class="removed">{{ f.before|fact }}</span>{% endif %}
 {% if f.after is not none %}<span class="added">{{ f.after|fact }}</span>{% else %}no longer held{% endif %}</li>{% endfor %}</ul>
<p>{% if c.shows.kind == "third_party" %}{{ c.shows.systems_depending|length }} systems depend on it.{% else %}It operates {{ c.shows.systems_operated|length }} systems.{% endif %}
{% if c.shows.rules_reading_these_facts %}{{ c.shows.rules_reading_these_facts|length }} scoping rules read these facts.{% endif %}</p>
{% if c.shows.scoping_that_would_change %}<ul>{% for e in c.shows.scoping_that_would_change %}<li>Rule {{ e.rule_id }} for {{ e.system_id }}: <span class="removed">{{ e.before|replace("_", " ") }}</span> <span class="added">{{ e.after|replace("_", " ") }}</span></li>{% endfor %}</ul>
{% elif c.shows.rules_reading_these_facts %}<p>No system's scoping changes.</p>{% endif %}{% endif %}
{% if c.risk %}{{ at_stake(c.risk) }}{% endif %}
<p>{% if not fresh %}{{ again("decline" if c.stale else "commit") }}
{% else %}{% if not c.stale %}<form class="inline" method="post" action="/entity-changes/{{ c.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="approve">
<button class="primary">Commit</button></form> {% endif %}
<form class="inline" method="post" action="/entity-changes/{{ c.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% endif %}</p></div>{% endfor %}
{% for a in approvals %}<div class="card" id="approval-{{ a.id }}"><h2>{{ a.title }}</h2>
<p class="muted">Prepared by {{ a.drafted_by }}. In force from {{ a.effective_from }}.</p>
{% if a.stale %}<p class="note">This can no longer be approved: the draft changed after it was prepared.</p>
{% elif a.shows.retire %}<p><strong>Approving this retires the document.</strong>
 Its {{ a.shows.statements_ending }} statements stop applying from {{ a.effective_from }}.</p>
{% else %}<p><strong>Approving this publishes version {{ a.shows.version }}, exactly as follows.</strong></p>
<ul>{% for c in a.shows.changes.added %}<li class="added">Added: {{ c.text }}</li>{% endfor %}
{% for c in a.shows.changes.changed %}<li>Changed: <span class="removed">{{ c.before }}</span> <span class="added">{{ c.after }}</span></li>{% endfor %}
{% for c in a.shows.changes.removed %}<li class="removed">Removed: {{ c.text }}</li>{% endfor %}</ul>
<p>{{ a.shows.changes.unchanged }} statements are unchanged.
{% if a.shows.asks_audience_again %}{{ a.shows.people_asked }} people will be asked to accept it.{% else %}Nobody will be asked to accept it again.{% endif %}</p>
{% for k, v in a.shows.meta.items() %}<p>Also changes {{ k|replace("_", " ") }} to {{ v }}.</p>{% endfor %}{% endif %}
<p>{% if not fresh %}{{ again("decline" if a.stale else "approve") }}
{% else %}{% if not a.stale %}<form class="inline" method="post" action="/approvals/{{ a.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="approve">
<button class="primary">Approve</button></form> {% endif %}
<form class="inline" method="post" action="/approvals/{{ a.id }}">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="decision" value="decline">
<button>Decline</button></form>{% endif %}</p></div>{% endfor %}{% endblock %}""",
}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def exchange_code(token_endpoint: str, fields: dict) -> dict:
    data = urllib.parse.urlencode(fields).encode()
    request = urllib.request.Request(
        token_endpoint, data=data, headers={"Accept": "application/json"}
    )
    with httpsafe.urlopen(request, timeout=10) as response:
        return json.load(response)


def first_run_code(
    service: Service, settings: OidcSettings, given: str | None = None
) -> str | None:
    """The code that lets the first person to sign in set Pallas up (STACK 23),
    or None once it has been. PALLAS_SETUP_CODE where it is set (at least 16
    characters); otherwise a new one each start, printed to the server's log,
    which only whoever runs the server can read."""
    with service.store.reader() as r:
        if not r.ledger_is_empty():
            return None
    code = given or os.environ.get("PALLAS_SETUP_CODE", "").strip()
    if code and len(code) < 16:
        raise SystemExit("PALLAS_SETUP_CODE must be at least 16 characters")
    where = f"{settings.public_url}/claim"
    if code:
        print(f"Pallas is not set up: sign in at {where} with PALLAS_SETUP_CODE.", file=sys.stderr)
        return code
    code = secrets.token_urlsafe(18)
    print(f"Pallas is not set up: sign in at {where} with the setup code {code}", file=sys.stderr)
    return code


def create_app(
    service: Service,
    settings: OidcSettings,
    verifier: OidcVerifier | None = None,
    exchange: Callable[[str, dict], dict] = exchange_code,
    clock: Callable[[], float] = time.time,
    setup_code: str | None = None,
) -> Starlette:
    if len(settings.session_secret) < 32:
        raise SystemExit("PALLAS_SESSION_SECRET must be set to at least 32 random characters")
    if not settings.client_id:
        raise SystemExit("PALLAS_OIDC_CLIENT_ID is not set; the web view needs it")
    verifier = verifier or OidcVerifier(settings)
    claim_code = first_run_code(service, settings, setup_code)
    secure = settings.public_url.startswith("https://")
    env = Environment(loader=DictLoader(TEMPLATES), autoescape=select_autoescape(default=True))
    env.filters["fact"] = lambda v: (
        ("yes" if v else "no")
        if isinstance(v, bool)
        else ", ".join(v)
        if isinstance(v, list)
        else v
    )
    # Raw HTML in a document is shown as text, never as markup (STACK 10).
    markdown = MarkdownIt("commonmark", {"html": False})

    # --- signed cookies ---

    def seal(data: dict) -> str:
        body = _b64(json.dumps(data, separators=(",", ":")).encode())
        mac = hmac.new(settings.session_secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        return f"{body}.{mac}"

    def unseal(value: str | None) -> dict | None:
        if not value or "." not in value:
            return None
        body, mac = value.rsplit(".", 1)
        good = hmac.new(settings.session_secret.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, good):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        except ValueError:
            return None
        return data if data.get("exp", 0) > clock() else None

    def set_cookie(response: Response, name: str, data: dict, seconds: int) -> None:
        response.set_cookie(
            name,
            seal({**data, "exp": clock() + seconds}),
            max_age=seconds,
            httponly=True,
            samesite="lax",
            secure=secure,
            path="/",
        )

    # --- rendering ---

    def page(request: Request, name: str, status: int = 200, **context) -> HTMLResponse:
        session = unseal(request.cookies.get(SESSION_COOKIE))
        html = env.get_template(name).render(
            who=session["sub"] if session else None,
            flash=request.query_params.get("done"),
            csrf=session["csrf"] if session else "",
            fresh_minutes=FRESH_SECONDS // 60,
            fresh=session is not None and is_fresh(session),
            guest=getattr(request.state, "guest", False),
            **context,
        )
        return HTMLResponse(html, status_code=status, headers=HEADERS)

    def message(
        request: Request, title: str, text: str, status: int, sign_in_again: str | None = None
    ) -> HTMLResponse:
        return page(
            request, "message.html", status, title=title, message=text, sign_in_again=sign_in_again
        )

    def is_fresh(session: dict) -> bool:
        """Signed in at the provider within the last few minutes."""
        return clock() - session["auth_time"] <= FRESH_SECONDS

    def local(path: str | None) -> str:
        """Only ever send someone back to a page of ours."""
        return path if path and path.startswith("/") and not path.startswith("//") else "/"

    def signed_in(handler, guests: bool = False):
        """For a signed-in person. An auditor from outside the company is
        let through only to what `guests` says is theirs: the download of
        an audit they may read. Everything else shows them their audits.

        Handlers are plain functions. They read the record, which waits on
        the database, so they run on a worker thread: never on the event
        loop that every request shares."""

        async def wrapped(request: Request):
            session = unseal(request.cookies.get(SESSION_COOKIE))
            if session is None:
                target = urllib.parse.quote(local(request.url.path))
                return RedirectResponse(f"/login?next={target}", status_code=303)
            request.state.session = session
            # Signed in themselves, in this browser: a person, not an agent.
            request.state.who = Principal(id=session["sub"], human=True)
            form = await request.form() if getattr(handler, "takes_form", False) else None

            def run():
                if service.is_guest(request.state.who):
                    # An auditor from outside reads their audit through its
                    # tools, or downloads it; they are offered no other page.
                    request.state.guest = True
                    if not guests:
                        return page(
                            request,
                            "guest.html",
                            403,
                            title="Your audits",
                            audits=service.list_audits(request.state.who),
                        )
                try:
                    return handler(request) if form is None else handler(request, form)
                except PallasError as e:
                    status = 404 if e.code == "not_found" else 400
                    return message(request, "That could not be done", e.message, status)

            return await run_in_threadpool(run)

        return wrapped

    def form_of_ours(handler, fresh: bool, back: str | Callable[[FormData], str] = "/approvals"):
        """A form sent from this site by a signed-in person; for approving,
        one who signed in just now.

        A stale session is refused here, with a link to sign in again and
        come `back`: never redirected to the provider. The content security
        policy's form-action covers every redirect of a form's submission,
        so the browser would stop at the provider's door and show nothing
        (STACK 15). The pages show that link in place of the button anyway."""

        def wrapped(request: Request, form):
            session = request.state.session
            if not hmac.compare_digest(str(form.get("csrf", "")), session["csrf"]):
                return message(
                    request,
                    "That could not be done",
                    "The form was not sent from this site. Nothing was changed.",
                    403,
                )
            if fresh and not is_fresh(session):
                return message(
                    request,
                    "Sign in again",
                    f"This needs a sign-in from the last {FRESH_SECONDS // 60} minutes, and yours "
                    "is older. Nothing was changed.",
                    403,
                    sign_in_again=local(back(form) if callable(back) else back),
                )
            to, done = handler(request, form)
            joint = "&" if "?" in to else "?"
            return RedirectResponse(f"{to}{joint}done={urllib.parse.quote(done)}", status_code=303)

        wrapped.takes_form = True  # type: ignore[attr-defined]
        return signed_in(wrapped)

    # --- sign-in ---

    def login(request: Request):
        # A plain function: Starlette runs it on a worker thread, so reading
        # the provider's configuration never holds up the event loop.
        try:
            config = verifier.config()
        except AuthError as e:
            return message(request, "Sign-in is unavailable", str(e), 502)
        fresh = request.query_params.get("fresh") == "1"
        state, nonce = (secrets.token_urlsafe(24) for _ in range(2))
        # A PKCE verifier must be 43 to 128 characters (RFC 7636 4.1); providers refuse shorter.
        proof = secrets.token_urlsafe(48)
        query = {
            "response_type": "code",
            "client_id": settings.client_id,
            "redirect_uri": f"{settings.public_url}/callback",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64(hashlib.sha256(proof.encode()).digest()),
            "code_challenge_method": "S256",
        }
        if fresh:
            # Ask the provider to make the person sign in again, now.
            query |= {"prompt": "login", "max_age": "0"}
        response = RedirectResponse(
            f"{config['authorization_endpoint']}?{urllib.parse.urlencode(query)}", status_code=303
        )
        pending = {"state": state, "nonce": nonce, "proof": proof, "fresh": fresh}
        set_cookie(
            response, LOGIN_COOKIE, pending | {"next": local(request.query_params.get("next"))}, 600
        )
        return response

    def callback(request: Request):
        pending = unseal(request.cookies.get(LOGIN_COOKIE))
        if pending is None or not hmac.compare_digest(
            pending["state"], request.query_params.get("state", "")
        ):
            return message(
                request,
                "Sign-in failed",
                "The sign-in response did not match a request from this browser. Please try again.",
                400,
            )
        code = request.query_params.get("code")
        if not code:
            return message(
                request, "Sign-in failed", "The identity provider did not sign you in.", 400
            )
        try:
            tokens = exchange(
                verifier.config()["token_endpoint"],
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": f"{settings.public_url}/callback",
                    "client_id": settings.client_id,
                    "client_secret": settings.client_secret,
                    "code_verifier": pending["proof"],
                },
            )
            claims = verifier.verify(
                tokens["id_token"], audience=settings.client_id, nonce=pending["nonce"]
            )
            who = verifier.principal(claims)
        except AuthError as e:
            return message(request, "Sign-in failed", str(e), 400)
        except (KeyError, OSError, ValueError):
            return message(
                request,
                "Sign-in failed",
                "The identity provider could not be reached or gave an unusable answer.",
                502,
            )
        now = clock()
        # When the person actually signed in at the provider, if it says.
        signed_in_at = float(claims.get("auth_time", now))
        response = RedirectResponse(pending["next"], status_code=303)
        session = {
            "sub": who,
            "auth_time": min(signed_in_at, now),
            "csrf": secrets.token_urlsafe(24),
        }
        set_cookie(response, SESSION_COOKIE, session, SESSION_SECONDS)
        response.delete_cookie(LOGIN_COOKIE, path="/")
        return response

    def logout(request: Request):
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # --- pages ---

    @signed_in
    def home(request: Request):
        w = service.list_my_actions(request.state.who)
        counted = Counter(p["group"] for p in w["proposals_to_decide"])
        return page(
            request,
            "home.html",
            title="Waiting on you",
            w=w,
            proposal_groups=[(g, counted[g]) for g in GROUP_NAMES if counted[g]],
            group_names=GROUP_NAMES,
        )

    # --- proposals (STACK 27) ---

    @signed_in
    def proposals(request: Request):
        who = request.state.who
        group = request.query_params.get("kind") or None
        if group not in GROUP_NAMES:
            group = None
        counted = Counter(p["group"] for p in service.list_my_actions(who)["proposals_to_decide"])
        shown = service.proposals_to_decide(who, group)
        return page(
            request,
            "proposals.html",
            title="Proposals",
            proposals=shown,
            shown_groups={p["group"] for p in shown},
            counts=[(g, counted[g]) for g in GROUP_NAMES if counted[g]],
            total=sum(counted.values()),
            names=GROUP_NAMES,
            group=group,
            back=f"/proposals?kind={group}" if group else "/proposals",
        )

    DEFAULT_REASON = {
        "accept": "Accepted in the web view",
        "reject": "Rejected in the web view",
    }

    def proposals_page(form) -> str:
        """Back to the proposals, as they were filtered."""
        back = str(form.get("back") or "")
        return back if back.startswith("/proposals") and not back.startswith("//") else "/proposals"

    def decide_one(who: Principal, pid: str, decision: str, rationale: str) -> str | None:
        """Decide one proposal; None if done, or why it was not."""
        try:
            service.decide_proposal(
                who,
                pid,
                decision,
                rationale or DEFAULT_REASON[decision],
                f"web:proposal:{pid}:{decision}",
            )
        except PallasError as e:
            if e.code in ("conflict", "not_found", "stale_draft"):
                return e.message
            raise
        return None

    def decide_proposal(request: Request, form):
        pid = request.path_params["proposal_id"]
        decision = str(form.get("decision", ""))
        if decision not in DEFAULT_REASON:
            raise PallasError("invalid_input", "accept or reject", "decision")
        summary = service.get_proposal(pid)["summary"]
        rationale = " ".join(str(form.get("rationale", "")).split())
        back = proposals_page(form)
        if why := decide_one(request.state.who, pid, decision, rationale):
            return back, f"Nothing was changed: {summary}: {why}."
        done = "Accepted" if decision == "accept" else "Rejected"
        return back, f"{done}: {summary}."

    def decide_proposals(request: Request, form):
        decision = str(form.get("decision", ""))
        if decision == "accept_all":
            ids, decision = form.getlist("shown"), "accept"
        else:
            ids = form.getlist("ids")
        if decision not in DEFAULT_REASON:
            raise PallasError("invalid_input", "accept or reject", "decision")
        back = proposals_page(form)
        if not ids:
            return back, "Nothing was ticked. Nothing was changed."
        rationale = " ".join(str(form.get("rationale", "")).split())
        missed = []
        for pid in dict.fromkeys(str(i) for i in ids):
            if why := decide_one(request.state.who, pid, decision, rationale):
                missed.append(f"{pid} ({why})")
        done = len(dict.fromkeys(ids)) - len(missed)
        verb = "Accepted" if decision == "accept" else "Rejected"
        text = f"{verb} {done} proposal{'s' if done != 1 else ''}."
        if missed:
            text += f" Not {verb.lower()}: {'; '.join(missed)}."
        return back, text

    # --- the first-run claim (STACK 23) ---

    def unclaimed() -> bool:
        with service.store.reader() as r:
            return r.ledger_is_empty()

    @signed_in
    def claim_page(request: Request):
        return page(request, "claim.html", title="Set up Pallas", open=unclaimed())

    def claim(request: Request, form):
        code = str(form.get("code", "")).strip()
        if claim_code is None or not hmac.compare_digest(code.encode(), claim_code.encode()):
            raise PallasError("not_permitted_for_tier", "That is not the setup code.")
        who = request.state.who
        service.bootstrap(who, who.id)
        return "/", f"You are the first member of the governance function, {who.id}"

    @signed_in
    def documents(request: Request):
        listed = [d for d in service.list_documents() if d["state"] != "draft"]
        return page(request, "documents.html", title="Documents", documents=listed)

    @signed_in
    def document(request: Request):
        who = request.state.who
        d = service.get_document(request.path_params["document_id"])
        asks = service.list_my_acknowledgements(who)["items"]
        ask = next((a for a in asks if a["document_id"] == d["id"]), None)
        body = Markup(markdown.render(d["text"]["markdown"])) if d.get("text") else ""  # noqa: S704 - html is off
        return page(request, "document.html", title=d["title"], d=d, ask=ask, body=body)

    def accept(request: Request, form):
        did = request.path_params["document_id"]
        shown = service.get_document(did)
        # They accept the version the page showed them, not one published since.
        if str(shown["version"]) != str(form.get("version", "")):
            return f"/documents/{did}", "A newer version was published. Please read it."
        out = service.acknowledge(request.state.who, did)
        return f"/documents/{did}", f"You accepted version {out['version']}."

    def waiting(who: Principal) -> list[dict]:
        out = []
        for a in service.list_approvals(who):
            d = service.get_document(a["document_id"], who)
            stale = not a["shows"]["retire"] and service.approval_is_stale(a)
            out.append(a | {"title": d["title"], "stale": stale})
        return out

    @signed_in
    def approvals(request: Request):
        return page(
            request,
            "approvals.html",
            title="Approvals",
            approvals=waiting(request.state.who),
            entity_changes=service.list_entity_changes(request.state.who),
            adoptions=service.list_source_adoptions(request.state.who),
            exception_decisions=service.list_exception_decisions(request.state.who),
            audits=audits_to_open(request.state.who),
            role_grants=service.list_role_grant_drafts(request.state.who),
            tier_drafts=service.list_tier_drafts(request.state.who),
        )

    def audits_to_open(who: Principal) -> list[dict]:
        """Drafted audits, as a person in the governance function opens them:
        with the names of what they give access to."""
        with service.store.reader() as r:
            if GOVERNANCE not in roles(r, who.id):
                return []
            out = []
            for a in service.list_audits(who):
                if a["state"] != "draft":
                    continue
                sources = [r.get("source", s) or {} for s in a["source_ids"]]
                systems = [r.get("system", s) or {} for s in a["system_ids"]]
                out.append(
                    a
                    | {
                        "sources": [
                            " ".join(x for x in (s.get("name"), s.get("version")) if x) or sid
                            for s, sid in zip(sources, a["source_ids"], strict=True)
                        ],
                        "systems": [
                            s.get("name") or sid
                            for s, sid in zip(systems, a["system_ids"], strict=True)
                        ],
                    }
                )
        return out

    @signed_in
    def audits(request: Request):
        who = request.state.who
        with service.store.reader() as r:
            governs = GOVERNANCE in roles(r, who.id)
        requests = service.list_evidence_requests(who)
        listed = [
            a
            | {
                "open_requests": sum(
                    1 for x in requests if x["audit_id"] == a["audit_id"] and x["state"] == "open"
                ),
                "answered_requests": sum(
                    1
                    for x in requests
                    if x["audit_id"] == a["audit_id"] and x["state"] == "answered"
                ),
            }
            for a in service.list_audits(who)
            if a["state"] != "declined"
        ]
        return page(request, "audits.html", title="Audits", audits=listed, governs=governs)

    def audit_package(request: Request):
        """The package as a zip, for staff and for the audit's own auditors."""
        bundle = service.get_audit_bundle(
            request.state.who,
            request.path_params["audit_id"],
            request.query_params.get("as_of") or None,
        )
        return Response(
            bundle["content"],
            media_type="application/zip",
            headers=HEADERS
            | {"Content-Disposition": f'attachment; filename="{bundle["filename"]}"'},
        )

    def decide_audit(request: Request, form):
        aid = request.path_params["audit_id"]
        decision = form.get("decision")
        if decision == "approve":
            service.commit_audit(request.state.who, aid)
            return "/audits", "Done: the audit is open to its auditors."
        if decision == "close":
            service.close_audit(request.state.who, aid)
            return "/audits", "Done: the audit is closed. Its auditors read nothing more of it."
        service.decline_audit(request.state.who, aid)
        return "/approvals", "Declined. The audit was not opened."

    def decide(request: Request, form):
        aid = request.path_params["approval_id"]
        if form.get("decision") == "approve":
            out = service.commit_approval(request.state.who, aid)
            return "/approvals", f"Done: {out['document_id']} is {out['state']}."
        service.decline_approval(request.state.who, aid)
        return "/approvals", "Declined. The draft is as it was."

    def decide_entity(request: Request, form):
        cid = request.path_params["change_id"]
        if form.get("decision") == "approve":
            out = service.commit_entity_change(request.state.who, cid)
            return "/approvals", f"Done: {out['entity_id']} is changed."
        service.decline_entity_change(request.state.who, cid)
        return "/approvals", "Declined. The entity is as it was."

    def decide_role_grant(request: Request, form):
        gid = request.path_params["grant_id"]
        if form.get("decision") == "approve":
            out = service.commit_role_grant(request.state.who, gid)
            return "/approvals", f"Done: {out['person']} holds {', '.join(out['roles'])}."
        service.decline_role_grant(request.state.who, gid)
        return "/approvals", "Declined. Their roles are as they were."

    def decide_tiers(request: Request, form):
        tid = request.path_params["draft_id"]
        if form.get("decision") == "approve":
            out = service.commit_tiers(request.state.who, tid)
            changed = ", ".join(f"{c['tier']} v{c['version']}" for c in out["changed"])
            return "/approvals", f"Done: {changed}, in force from {out['effective_from']}."
        service.decline_tiers(request.state.who, tid)
        return "/approvals", "Declined. The tiers are as they were."

    def decide_adoption(request: Request, form):
        aid = request.path_params["adoption_id"]
        if form.get("decision") == "approve":
            out = service.commit_source_adoption(request.state.who, aid)
            return "/approvals", f"Done: {out['source_id']} is adopted."
        service.decline_source_adoption(request.state.who, aid)
        return "/approvals", "Declined. The source is as it was."

    def decide_exception(request: Request, form):
        did = request.path_params["decision_id"]
        if form.get("decision") == "approve":
            out = service.commit_exception_decision(request.state.who, did)
            return "/approvals", f"Done: {out['exception_id']} is {out['state']}."
        service.decline_exception_decision(request.state.who, did)
        return "/approvals", "Declined. The exception is as it was."

    @signed_in
    def tiers(request: Request):
        with service.store.reader() as r:
            governs = GOVERNANCE in roles(r, request.state.who.id)
        t = service.list_criticality_tiers()
        evidence = service.list_tier_evidence(request.state.who)
        return page(
            request,
            "tiers.html",
            title="Criticality tiers",
            t=t,
            governs=governs,
            evidence=evidence,
        )

    def set_tiers(request: Request, form):
        now = service.list_criticality_tiers()
        held, confirmed = {x["tier"]: x for x in now["tiers"]}, now["confirmed"]
        definitions = {
            t: text
            for t in held
            if (text := " ".join(str(form.get(t, "")).split()))
            and (not confirmed or text != held[t]["definition"])
        }
        rules: list[str] | None = [
            x.strip() for x in str(form.get("rules", "")).splitlines() if x.strip()
        ]
        if confirmed and rules == held["tier_1"]["rules"]:
            rules = None
        body = json.dumps([definitions, rules, form.get("effective_from")], sort_keys=True)
        out = service.set_criticality_tiers(
            request.state.who,
            definitions=definitions,
            rules=rules,
            effective_from=str(form.get("effective_from") or "") or None,
            rationale=str(form.get("rationale", "")),
            idempotency_key="web:tiers:" + hashlib.sha256(body.encode()).hexdigest()[:16],
        )
        changed = ", ".join(f"{c['tier']} v{c['version']}" for c in out["changed"])
        return "/tiers", f"Done: {changed}, in force from {out['effective_from']}."

    def stylesheet(request: Request):
        return Response(CSS, media_type="text/css", headers={"Cache-Control": "max-age=3600"})

    # --- feeds ---

    def feed_reader(request: Request) -> Response | None:
        """Refuse a request for a feed unless it carries a token naming a
        service granted that feed: a service's own client-credentials token
        names `client:<client id>`. A person's browser session is no grant."""
        name = request.path_params["feed"]
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        try:
            if scheme.lower() != "bearer" or not token:
                raise AuthError("no token")
            reader = verifier.feed_reader(token)
        except AuthError:
            return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        if f"reader:{name}" not in FEED_READERS:
            return Response(status_code=404)
        with service.store.reader() as r:
            if f"reader:{name}" not in roles(r, reader):
                return Response(status_code=403)
        if request.query_params.get("schema", "1") != "1":
            return Response("schema 1 is the only one served\n", status_code=400)
        return None

    def ndjson(lines: list[dict]) -> Response:
        body = "".join(json.dumps(line) + "\n" for line in lines)
        return Response(
            body, media_type="application/x-ndjson", headers={"Cache-Control": "no-store"}
        )

    def moment(request: Request, name: str) -> datetime | None:
        value = request.query_params.get(name)
        if value is None:
            return None
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            raise PallasError("invalid_input", "an ISO 8601 date or time", name) from None
        return at if at.tzinfo else at.replace(tzinfo=UTC)

    def snapshot_lines(request: Request) -> list[dict]:
        """A feed's schema-1 snapshot (FEEDS 1.3)."""
        as_of, known_at = moment(request, "as_of"), moment(request, "known_at")
        if request.path_params["feed"] == "acknowledgements":
            return service.acknowledgement_feed(as_of, known_at)
        if request.path_params["feed"] == "criticality-tiers":
            return service.criticality_tiers_snapshot(as_of, known_at)
        if request.path_params["feed"] == "third-parties":
            return service.third_parties_snapshot(as_of, known_at)
        if request.path_params["feed"] == "agent-work":
            return service.agent_work_snapshot(as_of, known_at)
        return service.expected_controls_snapshot(as_of, known_at)

    def change_lines(request: Request) -> list[dict] | None:
        """A feed's schema-1 changes after a cursor (FEEDS 1.3), or None for
        a feed with no change log."""
        changes = {
            "expected-controls": service.expected_controls_changes,
            "criticality-tiers": service.criticality_tiers_changes,
            "third-parties": service.third_parties_changes,
            "acknowledgements": service.acknowledgements_changes,
            "agent-work": service.agent_work_changes,
        }.get(request.path_params["feed"])
        if changes is None:
            return None
        try:
            limit = int(request.query_params.get("limit", 10_000))
        except ValueError:
            raise PallasError("invalid_input", "a whole number", "limit") from None
        return changes(request.query_params.get("after") or "", limit)

    def feed_snapshot(request: Request):
        """A feed's snapshot as JSON Lines, schema 1 (FEEDS 1)."""
        if refused := feed_reader(request):
            return refused
        try:
            return ndjson(snapshot_lines(request))
        except PallasError as e:
            return Response(f"{e.field}: {e.message}\n", status_code=400)

    def feed_changes(request: Request):
        """A feed's changes after a cursor as JSON Lines, schema 1 (FEEDS 1.3)."""
        if refused := feed_reader(request):
            return refused
        try:
            lines = change_lines(request)
        except PallasError as e:
            return Response(f"{e.field}: {e.message}\n", status_code=400)
        return Response(status_code=404) if lines is None else ndjson(lines)

    def unknown_parameter(request: Request, known: set[str]) -> Response | None:
        """The convention refuses a parameter it does not know (FEEDS 1.8)."""
        extra = sorted(set(request.query_params) - known)
        if extra:
            return Response(f"{extra[0]}: not a parameter of this endpoint\n", status_code=400)
        return None

    def recorded(seqs: list[int]) -> dict[int, datetime]:
        with service.store.reader() as r:
            return r.recorded_at_many(seqs)

    def common_snapshot(request: Request):
        """A feed's snapshot in the family's common line, schema 2 (FEEDS 1.8)."""
        if refused := feed_reader(request) or unknown_parameter(request, {"as_of", "known_at"}):
            return refused
        name = request.path_params["feed"]
        try:
            return ndjson(commonfeed.snapshot(name, snapshot_lines(request), recorded))
        except PallasError as e:
            return Response(f"{e.field}: {e.message}\n", status_code=400)

    def common_changes(request: Request):
        """A feed's changes in the family's common line, schema 2 (FEEDS 1.8)."""
        if refused := feed_reader(request) or unknown_parameter(request, {"after", "limit"}):
            return refused
        name = request.path_params["feed"]

        def last_record(key: dict, seq: int) -> dict | None:
            kind, id = commonfeed.STORED[name], commonfeed.stored_id(name, key)
            with service.store.reader() as r:
                return r.version_before(kind, id, seq)

        if "after" not in request.query_params:
            return Response("after: a cursor this feed gave, or 0\n", status_code=400)
        try:
            lines = change_lines(request)
        except PallasError as e:
            return Response(f"{e.field}: {e.message}\n", status_code=400)
        if lines is None:
            return Response(status_code=404)
        return ndjson(commonfeed.changes(name, lines, last_record))

    def feed_oscal(request: Request):
        """The expected-controls snapshot as OSCAL, in one zip (FEEDS 2.5)."""
        if refused := feed_reader(request):
            return refused
        if request.path_params["feed"] != "expected-controls":
            return Response(status_code=404)
        try:
            as_of, known_at = moment(request, "as_of"), moment(request, "known_at")
            docs = service.expected_controls_oscal(as_of, known_at)
        except PallasError as e:
            return Response(f"{e.field}: {e.message}\n", status_code=400)
        cursor = docs["catalog.json"]["catalog"]["metadata"]["version"]
        return Response(
            oscalexport.bundle(docs),
            media_type="application/zip",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="expected-controls-{cursor}.zip"',
            },
        )

    return Starlette(
        routes=[
            Route("/", home),
            Route("/documents", documents),
            Route("/documents/{document_id}", document),
            Route(
                "/documents/{document_id}/accept",
                form_of_ours(accept, fresh=False),
                methods=["POST"],
            ),
            Route("/proposals", proposals),
            Route(
                "/proposals",
                form_of_ours(decide_proposals, fresh=False, back=proposals_page),
                methods=["POST"],
            ),
            Route(
                "/proposals/{proposal_id}",
                form_of_ours(decide_proposal, fresh=False, back=proposals_page),
                methods=["POST"],
            ),
            Route("/approvals", approvals),
            Route("/approvals/{approval_id}", form_of_ours(decide, fresh=True), methods=["POST"]),
            Route(
                "/entity-changes/{change_id}",
                form_of_ours(decide_entity, fresh=True),
                methods=["POST"],
            ),
            Route(
                "/role-grants/{grant_id}",
                form_of_ours(decide_role_grant, fresh=True),
                methods=["POST"],
            ),
            Route(
                "/tier-drafts/{draft_id}",
                form_of_ours(decide_tiers, fresh=True),
                methods=["POST"],
            ),
            Route(
                "/adoptions/{adoption_id}",
                form_of_ours(decide_adoption, fresh=True),
                methods=["POST"],
            ),
            Route(
                "/exception-decisions/{decision_id}",
                form_of_ours(decide_exception, fresh=True),
                methods=["POST"],
            ),
            Route("/audits", audits),
            Route(
                "/audits/{audit_id}",
                form_of_ours(
                    decide_audit,
                    fresh=True,
                    # Closing is done from the list of audits; the rest from approvals.
                    back=lambda form: (
                        "/audits" if form.get("decision") == "close" else "/approvals"
                    ),
                ),
                methods=["POST"],
            ),
            Route("/audits/{audit_id}/package", signed_in(audit_package, guests=True)),
            Route("/claim", claim_page),
            Route("/claim", form_of_ours(claim, fresh=True, back="/claim"), methods=["POST"]),
            Route("/tiers", tiers),
            Route("/tiers", form_of_ours(set_tiers, fresh=True, back="/tiers"), methods=["POST"]),
            Route("/feeds/v1/{feed}/snapshot", common_snapshot),
            Route("/feeds/v1/{feed}/changes", common_changes),
            Route("/feeds/{feed}/snapshot", feed_snapshot),
            Route("/feeds/{feed}/changes", feed_changes),
            Route("/feeds/{feed}/oscal", feed_oscal),
            Route("/login", login),
            Route("/callback", callback),
            Route("/logout", logout),
            Route("/static/app.css", stylesheet),
        ],
        middleware=[Middleware(GZipMiddleware, minimum_size=1024)],
    )
