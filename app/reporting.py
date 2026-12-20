"""Quick issue choices and officer-only repeat-report signals.

Counts are reports and anonymous browser sessions, never verified students.
Similarities are leads for officer review, not confirmed duplicate decisions.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
from html import escape

from .db import get_conn

ISSUE_CHOICES = {
    'lighting': {'label': 'Light not working / flickering', 'description': 'A light is not working or is flickering.'},
    'aircon': {'label': 'Air conditioning / temperature', 'description': 'There is an air conditioning or temperature problem.'},
    'water': {'label': 'Water leak / blocked drain', 'description': 'There is a water leak or a blocked drain.'},
    'door': {'label': 'Door / access problem', 'description': 'A door or access point is not working properly.'},
    'furniture': {'label': 'Broken furniture / fixture', 'description': 'Furniture or a facility fixture is damaged.'},
    'cleaning': {'label': 'Spill / dirt / waste', 'description': 'An area needs cleaning because of a spill, dirt or waste.'},
    'signage': {'label': 'Missing / damaged sign', 'description': 'A sign is missing, damaged or difficult to read.'},
    'other': {'label': 'Other — describe it yourself', 'description': ''},
}


def init_schema():
    conn = get_conn()
    try:
        conn.execute('''CREATE TABLE IF NOT EXISTS report_details (
            ticket_code TEXT PRIMARY KEY,
            issue_kind TEXT NOT NULL DEFAULT '',
            session_id TEXT
        )''')
        # Match existing anonymous telemetry retention, rather than keeping a
        # browser identifier attached to an old report forever.
        cutoff = (datetime.now() - timedelta(days=180)).isoformat()
        conn.execute('''UPDATE report_details SET session_id=NULL
            WHERE ticket_code IN (SELECT code FROM tickets WHERE created_at<?)''', (cutoff,))
        conn.commit()
    finally:
        conn.close()


def resolve_description(kind, description):
    kind = (kind or '').strip()
    description = (description or '').strip()
    if kind and kind not in ISSUE_CHOICES:
        raise ValueError('Choose a valid issue type, or choose Other.')
    if len(description) > 2000:
        raise ValueError('Description is too long (2000 characters max)')
    if description and len(description) < 3:
        raise ValueError('Please add at least three characters, or leave extra details blank.')
    if not description:
        description = ISSUE_CHOICES.get(kind, {}).get('description', '')
    if not description:
        raise ValueError('Please describe the issue, or choose a common issue type.')
    return kind, description


def repeat_summary(days, similarity, open_only=False):
    days = max(1, min(int(days), 90))
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec='seconds')
    conn = get_conn()
    try:
        rows = conn.execute('''SELECT t.code, t.zone_code, t.asset_code, t.group_code,
            t.description, t.status, t.priority, t.created_at, d.issue_kind, d.session_id,
            z.label AS zone_label FROM tickets t
            LEFT JOIN report_details d ON d.ticket_code=t.code
            LEFT JOIN zones z ON z.code=t.zone_code
            WHERE t.created_at>=? ORDER BY t.created_at DESC, t.code DESC''', (since,)).fetchall()
    finally:
        conn.close()
    tickets = [dict(row) for row in rows]
    if open_only:
        tickets = [t for t in tickets if t['status'] not in {'RESOLVED', 'MERGED'}]
    # Bound expensive free-text comparisons to the same location and service.
    buckets, groups = {}, []
    daily = Counter(str(t['created_at'])[:10] for t in tickets)
    for ticket in tickets:
        kind = ticket.get('issue_kind') or ''
        asset = (ticket.get('asset_code') or '').strip().upper()
        structured = kind in ISSUE_CHOICES and kind != 'other'
        key = (ticket['zone_code'], asset, kind if structured else 'text:' + (ticket['group_code'] or ''))
        candidates = buckets.setdefault(key, [])
        group = next((g for g in candidates if structured or
            similarity(ticket['description'], g['example']) >= .5), None)
        if group is None:
            group = {'zone': ticket['zone_code'] or 'Unknown area',
                'zone_label': ticket['zone_label'] or ticket['zone_code'] or 'Unknown area',
                'issue': ISSUE_CHOICES[kind]['label'] if structured else (ticket['description'] or 'Unspecified issue')[:100],
                'issue_kind': kind, 'asset': asset, 'example': ticket['description'],
                'reports': 0, 'open_reports': 0, 'urgent_reports': 0,
                'sessions': set(), 'unattributed_reports': 0, 'codes': [],
                'latest_at': str(ticket['created_at']),
                'basis': 'Same area, selected issue type and asset (where supplied)' if structured else 'Similar descriptions in the same area and service group'}
            candidates.append(group); groups.append(group)
        group['reports'] += 1
        group['open_reports'] += ticket['status'] not in {'RESOLVED', 'MERGED'}
        group['urgent_reports'] += ticket['priority'] == 'P1'
        group['codes'].append(ticket['code'])
        if ticket.get('session_id'):
            group['sessions'].add(ticket['session_id'])
        else:
            group['unattributed_reports'] += 1
    repeated = []
    for group in groups:
        if group['reports'] < 2:
            continue
        repeated.append({k: v for k, v in group.items() if k not in {'sessions', 'example'}} |
                        {'reporting_sessions': len(group['sessions'])})
    repeated.sort(key=lambda g: (-g['reporting_sessions'], -g['open_reports'], -g['reports'], g['zone'], g['issue']))
    today = datetime.now().date()
    trend = [{'day': (today - timedelta(days=i)).isoformat(),
              'reports': daily[(today - timedelta(days=i)).isoformat()]}
             for i in range(days - 1, -1, -1)]
    return {'days': days, 'open_only': open_only, 'total_reports': len(tickets),
        'repeated_groups': len(repeated), 'reports_in_repeated_groups': sum(g['reports'] for g in repeated),
        'groups': repeated[:10], 'trend': trend,
        'note': 'Potential repeats, not confirmed duplicates. Reporting sessions are anonymous browsers, not verified student counts. Frequency never changes safety priority automatically.'}


INSIGHT_CSS = '''
.repeat-panel{color:#172033;font-family:ui-sans-serif,system-ui,sans-serif}
.repeat-panel *{box-sizing:border-box}.repeat-kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:16px 0}
.repeat-kpis div{padding:14px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:12px}.repeat-kpis b{display:block;font-size:24px}.repeat-kpis span,.repeat-note{font-size:12px;line-height:1.6;color:#64748b}
.repeat-row{padding:16px 0;border-bottom:1px solid #e2e8f0}.repeat-row h3{font-size:14px;margin:0 0 5px}.repeat-row p{font-size:12px;line-height:1.6;margin:4px 0;color:#475569}.repeat-track{height:12px;background:#e2e8f0;border-radius:6px;overflow:hidden;margin:9px 0}.repeat-track i{display:block;height:100%;background:#991b2b;border-radius:6px}.repeat-row summary{cursor:pointer;font-size:12px;color:#991b2b}.repeat-row a{color:#991b2b;font-size:12px;margin-right:12px}.repeat-trend{display:flex;align-items:end;gap:3px;height:100px;margin-top:12px;overflow:hidden}.repeat-trend div{flex:1;min-width:0;height:100%;display:flex;align-items:end}.repeat-trend i{display:block;background:#991b2b;width:100%;border-radius:3px 3px 0 0;min-height:2px}.repeat-empty{padding:20px;border:1px dashed #cbd5e1;border-radius:12px;color:#64748b;font-size:14px}.repeat-panel h2{font-size:16px;margin:24px 0 4px}.repeat-panel details{margin-top:8px}.repeat-panel .urgent{color:#991b2b;font-weight:700}
@media(max-width:480px){.repeat-kpis{grid-template-columns:1fr}.repeat-kpis div{display:flex;align-items:center;gap:12px}.repeat-kpis b{font-size:20px}}
'''


def render_insights(data):
    """Escaped, accessible HTML chart. No third-party chart library required."""
    groups = data['groups']
    peak = max([g['reports'] for g in groups] + [1])
    rows = []
    for group in groups:
        title = escape(group['issue'])
        location = escape(group['zone_label'] + (' · ' + group['asset'] if group['asset'] else ''))
        links = ''.join(f'<a href="/track?code={escape(code, quote=True)}" target="_blank" rel="noopener">{escape(code)}</a>' for code in group['codes'])
        urgent = f' · <span class="urgent">{group["urgent_reports"]} urgent</span>' if group['urgent_reports'] else ''
        unknown = f' · {group["unattributed_reports"]} without session data' if group['unattributed_reports'] else ''
        rows.append(f'''<article class="repeat-row"><h3>{title}</h3><p>{location}</p>
            <div class="repeat-track" role="img" aria-label="{group['reports']} reports, {group['open_reports']} unresolved"><i style="width:{round(group['reports']/peak*100)}%"></i></div>
            <p><strong>{group['reports']} reports</strong> · {group['open_reports']} unresolved · {group['reporting_sessions']} reporting sessions{urgent}{unknown}</p>
            <details><summary>Review related reports</summary><p>{escape(group['basis'])}. Confirm whether these describe the same fault before grouping.</p>{links}</details></article>''')
    ranked = ''.join(rows) or '<div class="repeat-empty">No repeated issues found in this period. Repeated reports will appear here as students submit them.</div>'
    trend_peak = max([d['reports'] for d in data['trend']] + [1])
    bars = ''.join(f'<div title="{escape(d["day"])}: {d["reports"]} reports"><i style="height:{round(d["reports"]/trend_peak*100)}%"></i></div>' for d in data['trend'])
    table_rows = ''.join(f'<tr><td>{escape(d["day"])}</td><td>{d["reports"]}</td></tr>' for d in data['trend'])
    first, last = data['trend'][0]['day'], data['trend'][-1]['day']
    return f'''<style>{INSIGHT_CSS}</style><section class="repeat-panel" aria-label="Repeated issue insights">
        <div class="repeat-kpis"><div><b>{data['total_reports']}</b><span>reports in this period</span></div><div><b>{data['repeated_groups']}</b><span>potential repeat groups</span></div><div><b>{data['reports_in_repeated_groups']}</b><span>reports in those groups</span></div></div>
        <h2>Most reported issues</h2><p class="repeat-note">Top 10, ranked by reporting sessions, then unresolved reports. Each bar shows the number of reports. These are signals for review, not automatic safety priorities.</p>{ranked}
        <h2>Reports over time</h2><div class="repeat-trend" role="img" aria-label="Daily report counts from {first} to {last}. Exact values are available in the table below.">{bars}</div><p class="repeat-note">{first} — {last} · Bar height shows reports per day.</p>
        <details><summary>View daily counts as a table</summary><table><caption>Reports by day</caption><thead><tr><th scope="col">Date</th><th scope="col">Reports</th></tr></thead><tbody>{table_rows}</tbody></table></details>
        <p class="repeat-note">{escape(data['note'])}</p></section>'''
