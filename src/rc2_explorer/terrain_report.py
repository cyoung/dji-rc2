"""Self-contained route review files. No network or external chart library."""

import csv
import io
import json
import math
from html import escape


def csv_report(p, dem):
    out = io.StringIO()
    rows = csv.writer(out)
    rows.writerow(["index", "original_index", "inserted", "lat", "lon", "distance_m",
                   "elevation_m", "original_relative_m", "corrected_relative_m",
                   "target_agl_m", "modeled_agl_m", "launch_elevation_m", "source",
                   "resolution_x_m", "resolution_y_m", "acquisition"])
    for i, s in enumerate(p.route):
        rows.writerow([i, s.original, s.original is None, s.xy[1], s.xy[0], round(s.distance, 3),
                       round(s.elevation, 4), round(s.before, 6), s.corrected, round(s.target, 6),
                       round(p.agl(s), 6), round(p.launch, 4), dem.source,
                       *[round(size, 3) for size in p.resolution], ", ".join(sorted(dem.dates))])
    return out.getvalue().encode()


STYLE = """
*{box-sizing:border-box}
body{font:16px/1.5 system-ui,sans-serif;margin:auto;padding:24px;max-width:1160px;
     background:#f4f6f6;color:#172e3b}
header{color:#006858;letter-spacing:.14em;font-weight:700;font-size:13px}
h1,h2{margin:.25em 0;line-height:1.2;overflow-wrap:anywhere}
h2{font-size:20px}
article,section{margin:18px 0;padding:20px;background:white;border-radius:12px;
                border:1px solid #d9e2e5}
p{margin:5px 0;overflow-wrap:anywhere}
aside{border-left:4px solid #c57624;padding:4px 16px;background:#fff6e7}
svg,input{width:100%}
svg{display:block;touch-action:pan-y}
svg text{font:14px system-ui;fill:#435766}
input{accent-color:#007066}
output{display:block;font-variant-numeric:tabular-nums;font-weight:600}
small{color:#49626f;font-size:14px}
"""
SCRIPT = """
for(const chart of document.querySelectorAll("article")){
  const rows=JSON.parse(chart.querySelector("script").textContent);
  const range=chart.querySelector("input"), cursor=chart.querySelector(".cursor");
  const plot=chart.querySelector("svg");
  function inspect(i){
    range.value=i;
    const [x,d,g,old,alt,target,label]=rows[i];
    cursor.setAttribute("transform","translate("+x+",0)");
    chart.querySelector("output").textContent=[
      label,d+" m along route","Surface "+g+" m","Original AGL "+old+" m",
      "Corrected AGL "+alt+" m", target===null?"":"Target "+target+" m"
    ].filter(Boolean).join("   ·   ");
  }
  range.oninput=()=>inspect(+range.value);
  plot.onpointermove=e=>{
    const r=plot.getBoundingClientRect(), x=(e.clientX-r.left)*1040/r.width;
    let l=0,h=rows.length-1;
    while(l<h){
      let m=(l+h)>>1;
      if((rows[m][0]+rows[m+1][0])/2<x) l=m+1;
      else h=m;
    }
    inspect(l);
  };
  inspect(0);
}
"""


def plot(title, rows, tolerance):
    # Distance, ground, original altitude, corrected altitude, target AGL, label, inserted.
    lo = math.floor(min(min(r[1:4]) for r in rows) - 2)
    hi = math.ceil(max(max(*r[1:4], r[1] + (r[4] or 0) + tolerance) for r in rows) + 2)
    span = rows[-1][0] or 1

    def x(d):
        return round(70 + 940 * d / span, 2)

    def y(z):
        return round(242 - 220 * (z - lo) / (hi - lo), 2)

    def line(series, color, extra=""):
        points = " ".join(f"{x(d)},{y(z)}" for d, z in series)
        return f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2.6" {extra}/>'

    content = [f'<article><h2>{title}</h2><small>Elevation (m) · Distance (m)</small>',
               f'<svg viewBox="0 0 1040 286" role="img" aria-label="{title}">']
    for i in range(6):
        z = lo + (hi - lo) * i / 5
        d = span * i / 5
        content.append(f'<path d="M70 {y(z)}h940" stroke="#dfe5e8"/>'
                       f'<text x="60" y="{y(z)+5}" text-anchor="end">{z:.1f}</text>'
                       f'<text x="{x(d)}" y="268" text-anchor="middle">{d:.0f}</text>')
    if rows[0][4] is not None:
        band = " ".join(f"{x(r[0])},{y(r[1]+r[4]+sign*tolerance)}"
                        for sign in (1, -1) for r in rows[::sign])
        content.append(f'<polygon points="{band}" fill="#bdebd9"/>')
    content.extend([
        line(((r[0], r[1]) for r in rows), "#85603f"),
        line(((r[0], r[2]) for r in rows), "#4265b0", 'stroke-dasharray="6 5"'),
        line(((r[0], r[3]) for r in rows), "#007066"),
    ])
    data = []
    for d, g, old, alt, target, label, inserted in rows:
        if label:
            color = "#bd4707" if inserted else "#007066"
            size = 6 if inserted else 4
            content.append(f'<circle cx="{x(d)}" cy="{y(alt)}" r="{size}" fill="{color}" '
                           f'stroke="white"><title>{label}</title></circle>')
        data.append([x(d), round(d, 1), round(g, 2), round(old - g, 2), round(alt - g, 2),
                     None if target is None else round(target, 2), label])
    content.append('<path class="cursor" d="M0 15v230" stroke="#223949" stroke-dasharray="4 3"/>'
                   f'</svg><input type="range" min="0" max="{len(rows)-1}" value="0" '
                   f'aria-label="Inspect {title}"><output></output>'
                   f'<script type="application/json">{json.dumps(data)}</script></article>')
    return "".join(content)


def html_report(name, p, summary, warnings, errors):
    survey = []
    index = 0
    for s in p.survey:
        label = ""
        if s.selected:
            label = f"#{index} " + ("added" if s.original is None else f"(original {s.original})")
            index += 1
        survey.append((s.distance, s.elevation, p.launch + s.before, p.launch + s.corrected,
                       s.target, label, s.original is None))
    approach = [(d, z, p.launch + p.route[0].before, p.launch + p.route[0].corrected,
                 None, "", False) for d, z in p.approach]
    title = escape(name)
    status = "Export blocked" if errors else "Modeled flight profile"
    body = [f'<!doctype html><html lang="en"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title} · Terrain</title><style>{STYLE}</style><body>'
            f'<header>RC2 &nbsp; / &nbsp; {status.upper()}</header><h1>{title}</h1><section>']
    brief = p.transit.brief()
    body.append(f"<aside><strong>{escape(brief)}</strong></aside>")
    body.extend(f"<p>{escape(line)}</p>" for line in summary if line != brief)
    body.append('</section><aside>')
    body.extend(f"<p>{escape(line)}</p>" for line in errors + warnings)
    body.extend(['</aside><p><b style="color:#85603f">━ Surface</b> &nbsp; '
                 '<b style="color:#4265b0">┄ Original</b> &nbsp; '
                 '<b style="color:#007066">━ Corrected</b> &nbsp; '
                 '<b style="color:#bd4707">● Added waypoint</b> &nbsp; Green band = target ± tolerance</p>',
                 '<small>Move over a chart or use its slider to inspect individual samples.</small>',
                 plot("Survey", survey, p.tolerance)])
    if approach[-1][0] > 0:
        body.append(plot("Approach estimate · level at waypoint 0 altitude", approach, 0))
    body.append(f'<script>{SCRIPT}</script></body></html>')
    return "".join(body).encode()
