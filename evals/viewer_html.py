"""Self-contained semantic HTML rendering for the Localgauge viewer."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from evals.schema2 import sandbox_name
from evals.viewer import ViewerIndex, setup_label


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def path_segment(value: object) -> str:
    return esc(quote("" if value is None else str(value), safe=""))


def query_string(values: Mapping[str, object]) -> str:
    return urlencode({key: value for key, value in values.items() if value is not None})


def pct(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    return f"{value * 100:.0f}%"


def seconds(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    return f"{value:.1f} s"


def json_pretty(value: object) -> str:
    return html.escape(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False), quote=False)


EVIDENCE_NOTES = {
    "measured": "Measured: read straight from the result files.",
    "derived": "Derived: calculated from the result files.",
    "inferred": "Inferred: estimated from earlier results under stated assumptions.",
}


def evidence_title(kind: str) -> str:
    """Return a title attribute that carries the evidence kind outside the main text."""
    return f' title="{esc(EVIDENCE_NOTES[kind])}"'


def plural(count: int, singular: str, many: str | None = None) -> str:
    return f"{count} {singular if count == 1 else (many or singular + 's')}"


def short_model_name(setup: Mapping[str, Any]) -> str:
    """Model name without repository, quant suffix or GGUF marker."""
    model = str(setup.get("model") or "Unknown model").rsplit("/", 1)[-1]
    if ":UD-" in model:
        model = model.split(":UD-", 1)[0]
    elif "-UD-" in model:
        model = model.split("-UD-", 1)[0]
    elif ":" in model:
        model = model.split(":", 1)[0]
    model = model.removesuffix("-GGUF")
    if model.startswith("caveling-"):
        model = "C" + model[1:]
    return model


def setup_quant(setup: Mapping[str, Any]) -> str | None:
    quant = setup.get("quant")
    model = str(setup.get("model") or "")
    if not quant and ":UD-" in model:
        quant = f"UD-{model.split(':UD-', 1)[1]}"
    elif not quant and "-UD-" in model:
        quant = f"UD-{model.split('-UD-', 1)[1]}"
    elif not quant and ":" in model:
        quant = model.rsplit(":", 1)[-1]
    return str(quant) if quant else None


def model_title(setup: Mapping[str, Any]) -> str:
    """Model and quant first, the way a row title should start."""
    quant = setup_quant(setup)
    name = short_model_name(setup)
    return f"{name} {quant}" if quant else name


def context_label(value: object) -> str | None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return None
    return f"{value // 1024}K" if value % 1024 == 0 else str(value)


def label_details(label: object) -> list[str]:
    """Settings parts of a stored display label, without the model or any run id."""
    parts = str(label or "").split(" · ")[1:]
    return [part for part in parts if not part.startswith("run ")]


CSS = """
:root{color-scheme:dark;--bg:oklch(17.5% .006 237);--surface:oklch(20.7% .010 248);--raise:oklch(23.6% .012 248);--line:oklch(29% .015 252);--ctl:oklch(51.4% .022 256);--ink:oklch(93.9% .005 248);--ink2:oklch(80.5% .014 252);--muted:oklch(66.6% .019 253);--local:oklch(75.9% .106 264);--frontier:oklch(78% .106 57);--pass:oklch(75.6% .107 161);--fail:oklch(73.7% .120 26);--caution:oklch(79.4% .110 84);--chip:oklch(25.7% .014 248);--sel:oklch(29.5% .053 264)}
html.light{color-scheme:light;--bg:oklch(97% .003 265);--surface:oklch(98.8% .002 265);--raise:oklch(95.4% .005 258);--line:oklch(90.5% .008 254);--ctl:oklch(61.4% .022 257);--ink:oklch(20.4% .011 261);--ink2:oklch(37.3% .021 259);--muted:oklch(48.6% .024 258);--local:oklch(48.9% .189 263);--frontier:oklch(49.4% .133 46);--pass:oklch(46.8% .102 159);--fail:oklch(47.7% .172 29);--caution:oklch(47.8% .101 75);--chip:oklch(94.8% .005 258);--sel:oklch(92.1% .028 265)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}a{color:var(--ink);text-decoration-color:var(--ctl);text-underline-offset:3px}button,select,input{font:inherit}.shell-header{background:var(--raise);border-bottom:1px solid var(--line)}.shell-header>div{max-width:1312px;margin:auto;padding:10px 24px;display:flex;align-items:center;gap:20px;flex-wrap:wrap}.brand{font-weight:750;text-decoration:none}.nav{display:flex;gap:2px;flex-wrap:wrap}.nav a{padding:8px 10px;border-radius:6px;text-decoration:none;color:var(--ink2)}.nav a[aria-current=page]{background:var(--chip);color:var(--ink);font-weight:650}.header-meta{margin-left:auto;display:flex;gap:8px;align-items:center}.theme{border:1px solid var(--ctl);border-radius:6px;background:transparent;color:var(--ink);height:34px;padding:0 10px;cursor:pointer}main{max-width:1312px;margin:auto;padding:28px 24px 64px;display:flex;flex-direction:column;gap:28px}h1,h2,h3,p{margin-top:0}.h1{font-size:30px;line-height:1.2}.h2{font-size:20px}.sub,.hint,.note{color:var(--muted)}.sub{max-width:75ch}.mono{font-family:ui-monospace,"SFMono-Regular",Menlo,Consolas,monospace;font-variant-numeric:tabular-nums}.panel{background:var(--surface);border:1px solid var(--line);border-radius:8px}.pad{padding:18px 20px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}.verdict{display:grid;grid-template-columns:minmax(0,7fr) minmax(0,5fr);gap:48px;padding:24px 0;border-block:1px solid var(--line)}.tag{display:inline-flex;border-radius:4px;background:var(--chip);color:var(--ink2);font:12px/22px ui-monospace,Menlo,monospace;padding:0 8px;gap:5px;white-space:nowrap}.resident{background:transparent;box-shadow:inset 0 0 0 1px var(--ink2)}.good{color:var(--pass)}.bad{color:var(--fail)}.caution{color:var(--caution)}.table-wrap{overflow-x:auto}.data{width:100%;border-collapse:collapse}.data th,.data td{text-align:left;vertical-align:top;padding:10px 12px;border-bottom:1px solid var(--line)}.data th{font-size:12px;color:var(--muted);white-space:nowrap}.data tbody tr:last-child td{border-bottom:0}.r{text-align:right!important}.controls{display:flex;align-items:end;gap:12px;flex-wrap:wrap}.field{display:flex;flex-direction:column;gap:5px;color:var(--ink2);font-weight:600}.field select{min-height:40px;background:var(--bg);color:var(--ink);border:1px solid var(--ctl);border-radius:6px;padding:0 10px}.btn{display:inline-flex;align-items:center;justify-content:center;min-height:40px;padding:0 14px;border:1px solid var(--ctl);border-radius:6px;background:transparent;color:var(--ink);text-decoration:none;cursor:pointer}.pf{display:inline-grid;place-items:center;min-width:24px;height:24px;border-radius:4px;font:700 12px ui-monospace,monospace}.pf.pass{color:var(--pass);box-shadow:inset 0 0 0 1px var(--pass)}.pf.fail{color:var(--fail);box-shadow:inset 0 0 0 1px var(--fail)}.interval{height:10px;background:var(--chip);border-radius:3px;position:relative;min-width:180px}.interval span{position:absolute;top:0;bottom:0;background:var(--local);border-radius:2px}.timing{display:flex;height:14px;border-radius:4px;overflow:hidden;background:var(--chip)}.timing .prompt{background:var(--local)}.timing .predicted{background:var(--frontier)}.timing .other{background:var(--line)}pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}details{border-top:1px solid var(--line);padding-top:16px}a:focus-visible,button:focus-visible,select:focus-visible{outline:2px solid var(--local);outline-offset:2px}.bench{display:flex;flex-direction:column;gap:28px}.bench-head,.spread{display:flex;justify-content:space-between;align-items:end;gap:16px;flex-wrap:wrap}.resident-panel{display:grid;grid-template-columns:minmax(240px,1fr) minmax(0,1.6fr);gap:24px;padding:20px 22px;border:2px solid var(--ink2)}.danger{color:var(--fail);border-color:var(--fail)}.stop-confirm{position:relative;display:flex;flex-direction:column;gap:8px;margin-top:8px;padding:12px;text-align:left;background:var(--caution);color:var(--bg);border-radius:6px}.stop-confirm[hidden]{display:none}.stop-confirm p{margin:0}@media(max-width:900px){.resident-panel{grid-template-columns:1fr}}@media(max-width:760px){.verdict{grid-template-columns:1fr}.header-meta{margin-left:0}main{padding-inline:16px}}
.json-link,.mono-link,td,th,select{overflow-wrap:anywhere;min-width:0}.header-meta{min-width:0;flex-wrap:wrap}.theme{white-space:nowrap}.group-row th{padding-block:12px 5px;background:var(--bg);color:var(--ink2);font-size:12px;text-transform:uppercase;letter-spacing:.06em}.overview-table{table-layout:fixed;font-size:13px}.overview-table th,.overview-table td{white-space:normal}.overview-table th:first-child,.overview-table td:first-child{position:sticky;left:0;background:var(--surface);z-index:1;width:18%}.overview-table th:nth-child(2),.overview-table td:nth-child(2){width:12%}.overview-table th:nth-child(3),.overview-table td:nth-child(3){width:18%}.overview-table th:nth-child(4),.overview-table td:nth-child(4){width:8%}.overview-table th:nth-child(5),.overview-table td:nth-child(5){width:15%}.overview-table th:nth-child(n+6),.overview-table td:nth-child(n+6){width:9%}.interval{overflow:visible;background:var(--graticule,var(--line));border:1px solid var(--ctl);height:12px;margin-bottom:6px}.interval span.interval-band{background:var(--local);border:1px solid var(--ink2);border-radius:1px}.interval-zero{position:absolute;left:50%;top:-3px;bottom:-3px;width:2px;background:var(--ink)}.interval-point{position:absolute;top:50%;width:8px;height:8px;background:var(--local);border:2px solid var(--surface);transform:translate(-50%,-50%);z-index:2}.strip-ruler{display:flex;justify-content:space-between;font:11px/1.2 ui-monospace,monospace;color:var(--muted);margin-top:2px}.strip-ruler b{color:var(--ink)}.machine-line{display:block;margin-top:3px;color:var(--muted)}.setting-difference{margin-top:4px;box-shadow:inset 0 0 0 1px var(--caution)}.btn.current,[aria-current=page].btn{background:var(--chip);box-shadow:inset 0 0 0 1px var(--local)}.token-note{font:600 14px ui-monospace,monospace}.inline-confirm{display:flex;flex-direction:column;gap:8px;margin-top:8px;padding:12px;text-align:left;background:var(--chip);border:1px solid var(--ctl);border-radius:6px}.inline-confirm[hidden]{display:none}.inline-confirm p{margin:0}.action-buttons{display:flex;gap:8px;flex-wrap:wrap}.preset-action{display:flex;flex-direction:column;align-items:stretch}.preset-action .btn{white-space:normal}.panel.table-wrap,.table-wrap{max-width:100%}.tag{white-space:normal}.no-wrap{white-space:nowrap}@media(max-width:900px){.overview-table{min-width:1080px}.resident-panel{grid-template-columns:1fr}}@media(max-width:480px){.shell-header>div{padding:8px 16px;gap:8px}.nav{width:100%}.nav a{padding:6px 8px}.resident-panel{padding:16px}.field,.field select{max-width:100%;width:100%}.controls{align-items:stretch}.data{max-width:100%}.data th,.data td{padding:8px}.tag{line-height:1.4;padding-block:3px}}
"""


CSS = CSS + """
@font-face{font-family:"IBM Plex Sans";src:url("/assets/fonts/PlexSansVar.woff2") format("woff2");font-weight:100 700;font-display:swap}
@font-face{font-family:"IBM Plex Sans Condensed";src:url("/assets/fonts/IBMPlexSansCondensed-Medium.woff2") format("woff2");font-weight:500;font-display:swap}
@font-face{font-family:"IBM Plex Sans Condensed";src:url("/assets/fonts/IBMPlexSansCondensed-SemiBold.woff2") format("woff2");font-weight:600;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/IBMPlexMono-Regular.woff2") format("woff2");font-weight:400;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/IBMPlexMono-Medium.woff2") format("woff2");font-weight:500;font-display:swap}
@font-face{font-family:"IBM Plex Mono";src:url("/assets/fonts/IBMPlexMono-SemiBold.woff2") format("woff2");font-weight:600;font-display:swap}
:root{--bg:oklch(16.5% .007 245);--well:oklch(14.6% .007 245);--surface:oklch(20.7% .010 248);--raise:oklch(23.6% .012 248);--chip:oklch(25.7% .014 248);--line:oklch(29.5% .014 252);--graticule:oklch(27.5% .012 252);--highlight:oklch(100% 0 0 / .045);--ink:oklch(93.9% .005 248);--ink2:oklch(80.5% .014 252);--muted:oklch(66.6% .019 253);--local:oklch(75.9% .106 264);--local-pale:oklch(75.9% .106 264 / .34);--frontier:oklch(78% .106 57);--hybrid:oklch(80.5% .014 252);--pass:oklch(75.6% .107 161);--fail:oklch(73.7% .120 26);--caution:oklch(79.4% .110 84);--resident-row:oklch(22.6% .022 262);--sans:"IBM Plex Sans",system-ui,sans-serif;--cond:"IBM Plex Sans Condensed","IBM Plex Sans",system-ui,sans-serif;--mono:"IBM Plex Mono",ui-monospace,Menlo,Consolas,monospace}
html.light{--bg:oklch(95.8% .005 85);--well:oklch(93.6% .006 85);--surface:oklch(98.8% .003 85);--raise:oklch(96.6% .005 85);--chip:oklch(92.6% .007 85);--line:oklch(84% .010 80);--graticule:oklch(88.5% .010 80);--highlight:oklch(100% 0 0 / .8);--ink:oklch(21% .012 260);--ink2:oklch(35.5% .018 260);--muted:oklch(46.5% .02 258);--local:oklch(48.9% .189 263);--local-pale:oklch(48.9% .189 263 / .3);--frontier:oklch(49.4% .133 46);--hybrid:oklch(44% .026 259);--pass:oklch(46.8% .102 159);--fail:oklch(47.7% .172 29);--caution:oklch(47.8% .101 75);--resident-row:oklch(94.2% .009 85)}
html{-webkit-text-size-adjust:100%}body{font:16px/1.6 var(--sans);background:var(--bg)}main>section,.grid,.verdict,.overview-reading{min-width:0}.table-wrap,.panel.table-wrap{width:100%;max-width:100%;min-width:0;overflow-x:auto}a{color:var(--ink);text-decoration-color:var(--ctl)}button,select,input{font-family:var(--sans)}.mono,.num{font-family:var(--mono);font-variant-numeric:tabular-nums}.label{font:600 11.5px/1.2 var(--cond);letter-spacing:.09em;text-transform:uppercase;color:var(--muted)}.shell-header{background:var(--surface);box-shadow:inset 0 -1px 0 var(--highlight)}.shell-header>div{max-width:1360px;min-height:52px;padding:0 28px;gap:26px;flex-wrap:nowrap}.brand{display:flex;align-items:center;gap:9px;font:600 16px/1 var(--sans);letter-spacing:-.01em}.brand-glyph{width:22px;height:16px}.nav{height:52px;flex-wrap:nowrap}.nav a{display:flex;align-items:center;padding:0 11px;border-radius:0;border-bottom:2px solid transparent;color:var(--ink2);font-weight:500;white-space:nowrap}.nav a[aria-current=page]{background:transparent;border-bottom-color:var(--ink);color:var(--ink);font-weight:600}.header-meta{gap:8px;flex-wrap:nowrap}.resident-chip{display:inline-flex;gap:8px;max-width:320px;overflow:hidden;text-overflow:ellipsis}.theme{display:grid;place-items:center;width:34px;min-width:34px;height:34px;padding:0}.theme svg{width:16px;height:16px}.theme .sun{display:none}html.light .theme .sun{display:block}html.light .theme .moon{display:none}main{max-width:1360px;padding:30px 28px 72px;gap:0}h1,h2,h3,p{margin-top:0}.h1{font-size:28px;line-height:1.15;letter-spacing:-.015em}.h2{font-size:20px;line-height:1.25}.sub,.hint,.note{color:var(--muted)}.sub{max-width:72ch}.panel{border-color:var(--line);box-shadow:inset 0 1px 0 var(--highlight)}.tag{background:var(--chip);font-family:var(--mono);white-space:nowrap}.resident{border:1px solid var(--line);box-shadow:inset 0 1px 0 var(--highlight);background:var(--well)}.btn{min-height:34px;padding:0 12px;background:var(--raise);box-shadow:inset 0 1px 0 var(--highlight)}.evidence{display:inline-block;font:500 11px/16px var(--mono);padding:0 5px;border-radius:3px;color:var(--muted);vertical-align:1px;white-space:nowrap}.evidence.measured{border:1px solid var(--ctl)}.evidence.derived{border:1px dashed var(--ctl)}.evidence.inferred{border:1px dotted var(--ctl);font-style:italic}.well{background:var(--well);border:1px solid var(--line);border-radius:6px;box-shadow:inset 0 1px 2px oklch(0% 0 0 / .24)}.skip-link{position:absolute;left:12px;top:-40px;background:var(--surface);border:1px solid var(--line);padding:6px 10px;z-index:10}.skip-link:focus{top:10px}
.overview-head{display:flex;flex-direction:column;gap:20px;padding-bottom:22px;border-bottom:1px solid var(--line)}.overview-head .crumb{margin:0 0 8px}.overview-head h1{margin:0;font:600 28px/1.15 var(--sans)}.overview-head h1 .on{color:var(--muted);font-weight:400}.overview-controls{display:flex;gap:20px;align-items:end;flex-wrap:wrap}.overview-controls .field{min-width:190px}.overview-reading{display:grid;grid-template-columns:minmax(0,1.4fr) minmax(340px,1fr);gap:40px;padding:28px 0 30px;border-bottom:1px solid var(--line)}.overview-reading h2{font:600 24px/1.28 var(--sans);letter-spacing:-.01em;max-width:36ch;text-wrap:balance;margin:6px 0 18px}.reading-list{display:grid;margin:0;border-top:1px solid var(--line)}.reading-list>div{display:grid;grid-template-columns:118px 46px minmax(0,1fr);gap:14px;align-items:center;padding:7px 0;border-bottom:1px solid var(--line-soft,var(--line))}.reading-list dt{font:600 11.5px/1.3 var(--cond);letter-spacing:.09em;text-transform:uppercase;color:var(--muted)}.reading-list dd{margin:0}.reading-number{font:500 20px/1 var(--mono);text-align:center;padding:5px 0;border-radius:5px;background:var(--well);border:1px solid var(--line)}.resident-plate{display:flex;flex-direction:column;gap:14px;padding:16px 18px;background:transparent}.resident-plate-top{display:flex;justify-content:space-between;gap:12px}.resident-plate dl{margin:0;padding:4px 12px}.resident-plate dl>div{display:grid;grid-template-columns:104px minmax(0,1fr);gap:12px;padding:7px 0;border-bottom:1px solid var(--line)}.resident-plate dl>div:last-child{border:0}.resident-plate dt{font:600 11px/1.3 var(--cond);letter-spacing:.09em;text-transform:uppercase;color:var(--muted)}.resident-plate dd{margin:0;font:13px/1.45 var(--mono);color:var(--ink2)}.section-heading{display:flex;justify-content:space-between;align-items:baseline;gap:16px;margin:34px 0 12px;flex-wrap:wrap}.section-heading h2{font:600 18px/1.3 var(--sans);margin:0}.section-heading p{margin:0;color:var(--muted);font-size:13.5px}.overview-table-shell{border:1px solid var(--line);border-radius:8px;background:var(--surface);overflow-x:auto;box-shadow:inset 0 1px 0 var(--highlight)}.overview-a-table{width:100%;min-width:1180px;border-collapse:separate;border-spacing:0;font-size:13px}.overview-a-table thead th{background:var(--raise);padding:12px 14px 10px;border-bottom:1px solid var(--line);font:600 11.5px/1.3 var(--cond);letter-spacing:.08em;text-transform:uppercase;color:var(--muted);white-space:nowrap;text-align:left;vertical-align:bottom}.overview-a-table td{padding:9px 14px;border-bottom:1px solid var(--line);vertical-align:top}.overview-a-table .setup-column{position:sticky;left:0;z-index:1;width:250px;background:var(--surface);box-shadow:inset -1px 0 0 var(--line)}.overview-a-table thead .setup-column{z-index:2;background:var(--raise)}.overview-a-table .resident-overview-row td,.overview-a-table .resident-overview-row .setup-column{background:var(--resident-row)}.overview-a-table tbody tr:last-child td{border-bottom:0}.overview-a-table .group-row th{background:var(--bg);padding:9px 14px 8px;border-top:1px solid var(--line);border-bottom:1px solid var(--line);text-transform:none;font:inherit}.group-copy{display:flex;gap:10px;align-items:baseline;position:sticky;left:14px}.group-copy .label{color:var(--ink)}.group-copy span:not(.label){font:12px var(--mono);color:var(--muted)}.setup-cell{display:flex;gap:9px;min-height:48px}.setup-kind{flex:none;width:9px;height:9px;margin-top:6px;background:var(--local)}.setup-kind.frontier{background:var(--frontier);transform:rotate(45deg)}.setup-kind.hybrid{background:transparent;border:1px dashed var(--hybrid);border-radius:50%}.setup-name-row{display:flex;gap:7px;align-items:center;flex-wrap:wrap}.setup-name-row a{font-weight:600}.setup-chips{display:flex;gap:4px;flex-wrap:wrap;margin-top:4px}.chip-compact{font:500 11.5px/17px var(--mono);padding:0 6px;border-radius:4px;background:var(--chip);color:var(--ink2);white-space:nowrap}.chip-compact.differs{background:transparent;box-shadow:inset 0 0 0 1px var(--local);color:var(--ink)}.setup-meta{font:12px/1.4 var(--mono);color:var(--muted);margin-top:3px;display:flex;gap:8px;flex-wrap:wrap}.rate-line{font-family:var(--mono);white-space:nowrap}.rate-line strong{font-size:17px;font-weight:500}.rate-interval{font:12px/1.4 var(--mono);color:var(--muted);white-space:nowrap}.paired-column{width:350px}.paired-axis{position:relative;height:18px;margin:5px 0 7px;background:linear-gradient(var(--graticule),var(--graticule)) 0 50%/100% 1px no-repeat,repeating-linear-gradient(90deg,var(--graticule) 0 1px,transparent 1px 16.667%) 0 0/100% 100%}.paired-zero{position:absolute;left:66.667%;top:-4px;bottom:-4px;width:1px;background:var(--ink2);opacity:.65}.paired-band{position:absolute;top:3px;bottom:3px;background:var(--local-pale);border:1px solid var(--local);border-radius:2px}.paired-band.one-attempt{border-style:dashed}.paired-band.separated{border-width:2px}.paired-point{position:absolute;top:4px;width:10px;height:10px;margin-left:-5px;background:var(--local);box-shadow:0 0 0 2px var(--surface)}.paired-reference{position:absolute;top:2px;width:14px;height:14px;margin-left:-7px;border:2px solid var(--ink);background:var(--resident-row)}.paired-copy{font:13px/1.4 var(--mono);white-space:nowrap}.paired-word{font:500 12.5px/1.4 var(--sans);color:var(--ink2);display:block}.paired-word strong{color:var(--ink)}.speed-value{font:13px/1.45 var(--mono);white-space:nowrap}.speed-note{font-size:12.5px;color:var(--muted);margin-top:2px}.speed-note strong{color:var(--pass)}.token-total,.failure-cell{font:12.5px/1.45 var(--mono)}.overview-legend{display:flex;justify-content:space-between;gap:14px 22px;flex-wrap:wrap;margin-top:14px;color:var(--muted);font-size:12.5px}.overview-legend-group{display:flex;gap:8px 18px;flex-wrap:wrap;align-items:center}.axis-phone{display:none}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}.interval-zero{left:66.667%}.overview-a-table .setup-column{width:290px}.overview-a-table td{padding-top:6px;padding-bottom:6px}.setup-chips{gap:3px}.chip-compact{font-size:10.8px;line-height:16px}.setup-meta{font-size:11.5px;line-height:1.25;gap:6px}.no-comparison{padding:4px 0;color:var(--muted)}.index-list{display:grid;gap:12px}.index-row{display:grid;grid-template-columns:minmax(0,2fr) minmax(180px,1fr) minmax(150px,auto);gap:16px;align-items:center;padding:16px 18px}.index-row h2{font-size:17px;margin:0 0 5px}.index-row p{margin:0}.index-meta{font-family:var(--mono);color:var(--muted)}
@media(max-width:1100px){.overview-reading{grid-template-columns:minmax(0,1fr)}}
@media(max-width:760px){.shell-header>div{padding:0 14px;gap:10px 12px;height:auto;min-height:52px;flex-wrap:wrap}.brand{margin-top:9px}.nav{order:3;width:100%;height:40px;overflow-x:auto}.header-meta{margin-left:auto}.resident-chip{display:none}main{padding:22px 14px 56px}.tag{max-width:100%;white-space:normal;overflow-wrap:anywhere}.overview-head h1{font-size:23px}.overview-reading h2{font-size:20px}.reading-list>div{grid-template-columns:48px minmax(0,1fr);gap:5px 12px}.reading-list dt{grid-column:1/-1}.overview-a-table,.overview-a-table tbody,.overview-a-table tr,.overview-a-table td,.overview-a-table th{display:block;min-width:0;width:auto}.overview-a-table{min-width:0}.overview-a-table thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}.overview-a-table tbody tr:not(.group-row){display:grid;grid-template-columns:minmax(0,1fr) auto;gap:7px 14px;padding:14px;border-bottom:1px solid var(--line)}.overview-a-table tbody tr:not(.group-row) td{padding:0;border:0;background:transparent!important}.overview-a-table .setup-column{position:static;box-shadow:none;width:auto;grid-column:1}.overview-a-table .rate-column{grid-column:2;grid-row:1;text-align:right}.overview-a-table .paired-column,.overview-a-table .speed-column,.overview-a-table .tokens-column,.overview-a-table .failures-column{grid-column:1/-1;width:auto;padding-top:4px!important}.overview-a-table .speed-column,.overview-a-table .tokens-column,.overview-a-table .failures-column{display:grid;grid-template-columns:76px minmax(0,1fr);gap:10px}.overview-a-table .speed-column>*,.overview-a-table .failures-column>*{grid-column:2}.overview-a-table td[data-mobile-label]::before{content:attr(data-mobile-label);font:600 11px/1.6 var(--cond);letter-spacing:.09em;text-transform:uppercase;color:var(--muted)}.overview-a-table .paired-column::before{display:block;margin-bottom:3px}.axis-phone{display:block;position:relative;height:13px;font:500 10.5px/1 var(--mono);color:var(--muted)}.axis-phone span{position:absolute;transform:translateX(-50%)}.axis-phone span:first-child{transform:none}.axis-phone span:last-child{transform:translateX(-100%)}.overview-table-shell{overflow:visible}.group-row th{padding:10px 14px}.index-row{grid-template-columns:1fr;gap:8px}.theme .moon,.theme .sun{width:16px}.overview-legend{display:block}.overview-legend-group{margin-bottom:7px}}
#bench-message.bad{color:var(--fail);font-weight:600}.run-error{display:inline-block;margin-right:8px;max-width:42ch;text-align:left;font-size:13.5px;vertical-align:middle}
@media(prefers-reduced-motion:no-preference){a,.btn,.nav a,.theme{transition:color .15s ease-out,border-color .15s ease-out,background-color .15s ease-out}}
"""

def shell(index: ViewerIndex, page: str, title: str, body: str, *, json_url: str, run_summary: str | None = None) -> str:
    resident = index.resident_setup_id or "not recognised"
    if index.resident_setup_id:
        match = next((record.get("setup") for record in index.records if (record.get("setup") or {}).get("id") == index.resident_setup_id), None)
        if match:
            context = context_label(match.get("context"))
            resident = model_title(match) + (f", {context}" if context else "")
    navigation = [
        ("Overview", "/overview", "overview"),
        ("Suites", "/suites", "suite"),
        ("Compare", "/compare?set=polyglot-10", "compare"),
        ("Bench", "/bench", "bench"),
        ("Machines", "/machines", "machine"),
    ]
    nav = "".join(
        f'<a href="{esc(url)}"{(" aria-current=\"page\"" if key == page else "")}>{esc(label)}</a>'
        for label, url, key in navigation
    )
    running = f'<a href="/bench" class="tag">{esc(run_summary)}</a>' if run_summary else ""
    gauge = '<svg class="brand-glyph" viewBox="0 0 22 16" aria-hidden="true"><path d="M2 14a9 9 0 0 1 18 0" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M11 14l4.2-5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><circle cx="11" cy="14" r="1.6" fill="currentColor"/></svg>'
    theme_icons = '<svg class="moon" viewBox="0 0 16 16" aria-hidden="true"><path d="M13.5 10.2A6 6 0 0 1 5.8 2.5a6 6 0 1 0 7.7 7.7z" fill="none" stroke="currentColor" stroke-width="1.4"/></svg><svg class="sun" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="3" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M8 1v1.6M8 13.4V15M1 8h1.6M13.4 8H15M3 3l1.1 1.1M11.9 11.9L13 13M3 13l1.1-1.1M11.9 4.1L13 3" stroke="currentColor" stroke-width="1.4"/></svg>'
    theme_script = """try{document.documentElement.classList.toggle('light',localStorage.getItem('localgauge-theme')==='light')}catch(e){}document.getElementById('theme').addEventListener('click',function(){var on=!document.documentElement.classList.contains('light');document.documentElement.classList.toggle('light',on);try{localStorage.setItem('localgauge-theme',on?'light':'dark')}catch(e){}})"""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title><style>{CSS}</style></head>
<body><a class="skip-link" href="#main">Skip to results</a><header class="shell-header"><div><a class="brand" href="/overview" aria-label="Localgauge overview">{gauge}Localgauge</a><nav class="nav" aria-label="Main">{nav}</nav><div class="header-meta">{running}<span class="tag resident resident-chip">Running now: {esc(resident)}</span><button class="theme" id="theme" type="button" aria-label="Switch to light or dark theme">{theme_icons}</button></div></div></header>
<main id="main">{body}<p class="hint">As JSON: <a class="mono json-link" href="{esc(json_url)}">{esc(json_url)}</a></p></main>
<script>{theme_script}</script></body></html>"""


def _rate_text(row: Mapping[str, Any]) -> str:
    interval = row.get("rate_interval") or {}
    return f"<b>{pct(row.get('rate'))}</b> · {row.get('passes', 0)}/{row.get('attempts', 0)} · {pct(interval.get('low'))}–{pct(interval.get('high'))}"


def _signed_points(value: object) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    points = value * 100
    return f"{points:+.0f} pts".replace("+0 pts", "0 pts")


def _interval_strip(interval: Mapping[str, Any], point: object = 0, *, ruler: bool = False, one_attempt: bool = False) -> str:
    low = interval.get("low")
    high = interval.get("high")
    if not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return '<span class="hint">not compared</span>'
    scale = lambda value: max(0.0, min(100.0, (float(value) + 1) / 1.5 * 100))
    left = scale(low)
    right = scale(high)
    point_left = scale(point) if isinstance(point, (int, float)) and not isinstance(point, bool) else scale(0)
    ruler_class = " ruler" if ruler else ""
    band_class = "interval-band one-attempt" if one_attempt else "interval-band"
    labels = '<div class="strip-ruler"><span>−100</span><span>−75</span><span>−50</span><span>−25</span><b>0</b><span>+25</span><span>+50 pts</span></div>' if ruler else ""
    clipped_values = [value for value in (low, high, point) if isinstance(value, (int, float)) and (value < -1 or value > 0.5)]
    clipping = "" if not clipped_values else f'<span class="hint">chart stops at +50 points; full values: {", ".join(_signed_points(value) for value in clipped_values)}</span>'
    return f'<div class="interval{ruler_class}" aria-hidden="true"><span class="interval-zero"></span><span class="{band_class}" style="left:{left:.2f}%;width:{max(1.0, right-left):.2f}%"></span><i class="interval-point" style="left:{point_left:.2f}%"></i></div>{labels}{clipping}'


def _plain_direction(direction: object) -> str:
    return {
        "b_better": "better",
        "a_better": "worse",
        "indistinguishable": "too close to call",
    }.get(str(direction), "not compared")


def _whole_points(value: object) -> str:
    """A point value as a whole number with a real minus sign, without a unit."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    points = round(value * 100)
    return f"−{abs(points)}" if points < 0 else f"+{points}" if points > 0 else "0"


def _points_with_range(point: object, low: object, high: object) -> str:
    return f"{_whole_points(point)} points (range {_whole_points(low)} to {_whole_points(high)})"


def _b_range_words(low: object, high: object) -> str:
    """Say where B's pass rate sits against A's, in points, without interval jargon."""
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (low, high)):
        return "range not reported"
    low_points, high_points = round(float(low) * 100), round(float(high) * 100)
    if high_points <= 0:
        return f"B is {abs(high_points)} to {abs(low_points)} points lower"
    if low_points >= 0:
        return f"B is {low_points} to {high_points} points higher"
    return f"B is between {abs(low_points)} points lower and {high_points} points higher"


COMPARISON_REASONS = {
    "fewer than five shared tasks": "fewer than 5 tasks in common",
    "different hardware": "different hardware",
    "resident unavailable": "nothing running to compare with",
}


def _plain_failure(value: object) -> str:
    return {
        "edited_tests": "Edited tests",
        "no_edit": "No edit",
        "out_of_scope": "Out of scope",
        "out_of_tokens": "Out of tokens",
        "ran_out_of_tokens_or_turns": "Out of tokens",
        "missed_review_finding": "Missed review finding",
        "server_error": "Server error",
        "timeout": "Timeout",
        "tool_error": "Tool error",
        "wrong_fix": "Wrong fix",
    }.get(str(value), str(value).replace("_", " ").capitalize())


CRITERIA_WORDS = {
    "test_failed": "tests failed",
    "no_implementation_diff": "no code change",
}


def _ms_seconds(value: object) -> str:
    """Milliseconds from a server timing, shown as seconds with one decimal."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "not reported"
    return f"{value / 1000:.1f}"


def _failure_text(categories: Mapping[str, Any]) -> str:
    counts: dict[str, int] = {}
    for name, count in categories.items():
        display = _plain_failure(name)
        counts[display] = counts.get(display, 0) + int(count)
    return ", ".join(f"{name} ×{count}" for name, count in sorted(counts.items())) or "none"


def _overview_setup_name(row: Mapping[str, Any]) -> str:
    model = short_model_name(row.get("setup") or {})
    label = str(row.get("label") or "")
    for variant in ("standard run", "long run"):
        if variant in label:
            return f"{model} · {variant}"
    return model


def _compact_count(value: object) -> str:
    if not isinstance(value, int) or isinstance(value, bool):
        return str(value)
    return f"{value // 1024}K" if value and value % 1024 == 0 else str(value)


def _overview_chips(row: Mapping[str, Any], *, resident: bool) -> str:
    setup = row.get("setup") or {}
    context = setup.get("context")
    sampling = setup.get("sampling") or {}
    settings = row.get("display_settings") or (row.get("record") or {}).get("settings") or {}
    max_tokens = sampling.get("max_tokens") or settings.get("max_tokens")
    chips = []
    quant = setup_quant(setup)
    if quant:
        chips.append(esc(quant))
    if isinstance(context, int) and not isinstance(context, bool):
        context_label = f"{context // 1024}K" if context % 1024 == 0 else str(context)
        chips.append(f"ctx {context_label}")
    if isinstance(max_tokens, int) and not isinstance(max_tokens, bool):
        max_label = f"{max_tokens // 1024}K" if max_tokens % 1024 == 0 else str(max_tokens)
        chips.append(f"max {max_label}")
    budget = row.get("reasoning_budget")
    if budget is None:
        budget = ((row.get("record") or {}).get("server", {}).get("launch") or {}).get("reasoning_budget")
    if budget is None and "reasoning budget" in str(row.get("label") or ""):
        match = re.search(r"reasoning budget (\d+)", str(row.get("label") or ""))
        budget = int(match.group(1)) if match else None
    if isinstance(budget, int) and not isinstance(budget, bool) and budget > 0:
        differs = resident and not row.get("is_resident")
        chips.append(f'reason {_compact_count(budget)}<span class="sr-only"> reasoning budget{(" (differs from the running model)" if differs else "")}</span>')
    launch = ((row.get("record") or {}).get("server") or {}).get("launch") or {}
    slots = launch.get("slots")
    concurrency = (row.get("display_settings") or {}).get("concurrency") or ((row.get("record") or {}).get("settings") or {}).get("concurrency")
    if isinstance(slots, int) and not isinstance(slots, bool) and slots > 1:
        chips.append(f"{slots} slots")
    if isinstance(concurrency, int) and not isinstance(concurrency, bool) and concurrency > 1:
        chips.append(f"conc {concurrency}")
    return "".join(f'<span class="chip-compact{(" differs" if resident and "reasoning budget" in chip else "")}">{chip}</span>' for chip in chips)


def _median(values: Sequence[float]) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    midpoint = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[midpoint]
    return (ordered[midpoint - 1] + ordered[midpoint]) / 2


def _half_minutes(seconds: float) -> str:
    halves = round(seconds / 30) / 2
    whole = int(halves)
    half = "½" if halves - whole else ""
    return f"{whole}{half} minute{'s' if halves != 1 else ''}"


def render_overview(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    task_set = data.get("task_set") or {}
    resident = data.get("resident")
    rows = list(data.get("rows", []))
    compared_rows = [row for row in rows if row.get("verdict")]
    comparisons = [row.get("verdict") or {} for row in compared_rows]
    above = sum(item.get("direction") == "b_better" for item in comparisons)
    below = sum(item.get("direction") == "a_better" for item in comparisons)
    open_count = sum(item.get("direction") == "indistinguishable" for item in comparisons)
    faster = [
        item for item in comparisons
        if isinstance((item.get("speed_gap_seconds") or {}).get("estimate"), (int, float))
        and isinstance((item.get("speed_gap_seconds") or {}).get("high"), (int, float))
        and (item.get("speed_gap_seconds") or {}).get("estimate") < 0
        and (item.get("speed_gap_seconds") or {}).get("high") < 0
    ]
    if resident:
        resident_name = model_title(resident.get("setup") or {})
        if above:
            headline = f"{plural(above, 'model')} beat {resident_name}."
        else:
            headline = f"No model beat {resident_name}."
        counts = []
        if open_count:
            counts.append(f"{open_count} {'is' if open_count == 1 else 'are'} too close to call")
        if below:
            counts.append(f"{below} did worse")
        if counts:
            sentence = " and ".join(counts)
            headline += f" {sentence[:1].upper()}{sentence[1:]}."
        if faster:
            saved = _half_minutes(abs(sum(float((item["speed_gap_seconds"] or {}).get("estimate") or 0) for item in faster) / len(faster)))
            faster_names = {
                _overview_setup_name(row)
                for row in compared_rows
                if row.get("verdict") in faster
            }
            faster_rows = [row for row in compared_rows if row.get("verdict") in faster]
            qwen_only = len(faster_names) == len(faster) and all(name.startswith("Qwen4") for name in faster_names)
            rates_not_separated = all((row.get("verdict") or {}).get("direction") == "indistinguishable" for row in faster_rows)
            subject = ("The two Qwen4 setups" if len(faster) == 2 else f"The {len(faster)} Qwen4 setups") if qwen_only else plural(len(faster), "model")
            rate_words = "are too close to call on pass rate but " if qwen_only and rates_not_separated else ""
            headline += f" {subject} {rate_words}finish the tasks both passed about {saved} sooner (median)."
    elif data.get("status") == "resident_ambiguous":
        headline = "The model running now matches more than one saved setup, so nothing is compared. Every result is still listed below."
    else:
        headline = "Can't tell which model is running now (not recognised or the server is unreachable), so nothing is compared. Every result is still listed below."

    missing = "" if data.get("status") == "ok" else f'<p class="panel pad caution">▲ {esc(str(data.get("resident_status") or data.get("status")).replace("_", " "))}</p>'
    skipped = sum(1 for item in data.get("coverage", {}).get("files", []) if item.get("coverage") == "failed")
    skipped_html = "" if not skipped else f'<p class="panel pad caution">▲ {plural(skipped, "result file")} couldn\'t be read and {"is" if skipped == 1 else "are"} left out of every number.</p>'
    resident_record = (resident or {}).get("record") or {}
    resident_tasks = (resident or {}).get("tasks") or []
    resident_median = _median([float(task.get("mean_seconds")) for task in resident_tasks if isinstance(task.get("mean_seconds"), (int, float)) and task.get("passes", 0) > 0])
    if resident:
        resident_setup = resident.get("setup") or {}
        resident_settings = (resident or {}).get("display_settings") or resident_record.get("settings") or {}
        resident_limits = resident_settings.get("max_tokens") or (resident_setup.get("sampling") or {}).get("max_tokens")
        resident_limit_label = f"max {int(resident_limits // 1024)}K tokens" if isinstance(resident_limits, int) and resident_limits % 1024 == 0 else f"max {resident_limits} tokens" if resident_limits else "token limit not reported"
        resident_timeout = resident_settings.get("timeout_seconds")
        resident_timeout_label = f"{resident_timeout} s per attempt" if resident_timeout else "time limit not reported"
        resident_failures = _failure_text((resident.get("failure_categories") or {}))
        resident_status = str(data.get("resident_status") or "not checked")
        resident_status_class = "good" if resident_status == "recognised" else "caution"
        resident_panel = f'''<aside class="panel resident-plate" aria-labelledby="resident-title"><div class="resident-plate-top"><div><p class="label">Running now · everything below is compared with this</p><h2 id="resident-title">{esc(_overview_setup_name(resident))}</h2></div><p class="mono"><span class="{resident_status_class}">●</span> {esc(resident_status)}</p></div><dl class="well"><div><dt>Pass rate</dt><dd{evidence_title("derived")}><strong>{pct(resident.get("rate"))}</strong> · {int(resident.get("passes") or 0)}/{int(resident.get("attempts") or 0)} · {pct((resident.get("rate_interval") or {}).get("low"))}–{pct((resident.get("rate_interval") or {}).get("high"))}</dd></div><div><dt>Typical task</dt><dd><strong>{f"{resident_median:.0f} s" if resident_median is not None else "not reported"}</strong> (median of passes)</dd></div><div><dt>Limits</dt><dd>{esc(resident_limit_label)} · {esc(resident_timeout_label)}</dd></div><div><dt>Failures</dt><dd>{esc(resident_failures)}</dd></div></dl><div class="action-buttons"><a class="btn" href="/suites/{path_segment(resident.get("run_id"))}">See its results</a><a class="btn" href="/bench">Run the benchmark again</a></div></aside>'''
    else:
        resident_panel = '<aside class="panel resident-plate"><p class="label">Running now</p><h2>Not recognised</h2><p class="hint">Nothing is compared until the running model is identified. Every result is still listed below.</p><a class="btn" href="/bench">Open Bench</a></aside>'

    if resident:
        resident_failure_counts = resident.get("failure_categories_display") or {}
        failure_total = sum(int(count) for count in resident_failure_counts.values())
        if len(resident_failure_counts) == 1 and failure_total:
            failure_words = f"all {next(iter(resident_failure_counts)).lower()}"
        else:
            failure_words = _failure_text(resident.get("failure_categories") or {})
        reading_rows = [
            ("Better", above, "pass more tasks, clearly"),
            ("Too close to call", open_count, "More tasks would settle these."),
            ("Worse", below, "pass fewer tasks, clearly"),
            ("Clearly faster", len(faster), "on the tasks both passed"),
            ("Its failures", sum((resident.get("failure_categories") or {}).values()), failure_words),
        ]
    else:
        reading_rows = [("Compared", 0, "Nothing is compared until the running model is identified."), ("Results", len(rows), "Rates, attempts and ranges still come from the saved results.")]
    reading_html = "".join(f'<div><dt>{esc(label)}</dt><dd class="reading-number">{count}</dd><dd class="hint">{esc(text)}</dd></div>' for label, count, text in reading_rows)

    group_order = {"resident": 0, "above": 1, "not_separated": 2, "below": 3, "other_machines": 4, "not_compared": 5}
    headings = {"resident": "Running now", "above": "Better", "not_separated": "Too close to call", "below": "Worse", "other_machines": "Other hardware", "not_compared": "Not compared"}
    descriptions = {"resident": "everything below is compared with this", "above": "whole range above zero", "not_separated": "range crosses zero; more tasks would settle it", "below": "whole range below zero", "other_machines": "not compared", "not_compared": "too few tasks in common, or nothing running"}
    ordered_rows = sorted(rows, key=lambda row: group_order.get(str(row.get("comparison_group") or "not_compared"), 9))
    grouped: list[str] = []
    present_groups = {str(row.get("comparison_group") or "not_compared") for row in ordered_rows}
    last_group = None
    for row in ordered_rows:
        group = str(row.get("comparison_group") or "not_compared")
        if last_group == "resident" and "above" not in present_groups:
            grouped.append('<tr class="group-row"><th colspan="6" scope="rowgroup"><div class="group-copy"><span class="label">Better</span><span>0</span><span>none</span></div></th></tr>')
            last_group = "above"
        if group != last_group:
            count = sum(1 for item in ordered_rows if item.get("comparison_group") == group)
            grouped.append(f'<tr class="group-row"><th colspan="6" scope="rowgroup"><div class="group-copy"><span class="label">{esc(headings.get(group, group))}</span><span>{count}</span><span>{esc(descriptions.get(group, ""))}</span></div></th></tr>')
            last_group = group
        verdict = row.get("verdict") or {}
        interval = verdict.get("interval") or {}
        speed = verdict.get("speed_gap_seconds") or {}
        attempts_each = row.get("attempts") // row.get("task_count", 1) if row.get("task_count") else 0
        one_attempt = attempts_each == 1
        if row.get("is_resident"):
            comparison = f'<div class="paired-axis" aria-hidden="true"><span class="paired-zero"></span><span class="paired-reference" style="left:66.667%"></span></div><span class="paired-copy">running now</span>'
            time_html = f'<div class="speed-value">{f"{resident_median:.0f} s" if resident_median is not None else "not reported"}</div><div class="speed-note">typical task (median of passes)</div>'
        elif verdict:
            low, high = interval.get("low"), interval.get("high")
            try:
                one_band = " one-attempt" if one_attempt else ""
                separated = " separated" if verdict.get("distinguishable") else ""
                left = max(0.0, min(100.0, (float(low) + 1) / 1.5 * 100))
                width = max(0.8, max(0.0, min(100.0, (float(high) + 1) / 1.5 * 100)) - left)
                point = max(0.0, min(100.0, (float(verdict.get("point", 0)) + 1) / 1.5 * 100))
                chart = f'<div class="axis-phone" aria-hidden="true"><span style="left:0">−100</span><span style="left:33.333%">−50</span><span style="left:66.667%">0</span><span style="left:100%">+50</span></div><div class="paired-axis" aria-hidden="true"><span class="paired-zero"></span><span class="paired-band{one_band}{separated}" style="left:{left:.2f}%;width:{width:.2f}%"></span><span class="paired-point" style="left:{point:.2f}%"></span></div>'
                clipped = float(low) < -1 or float(high) > 0.5 or float(verdict.get("point", 0)) > 0.5
                clip_note = f'<span class="paired-word">chart stops at +50 points; full value {_whole_points(verdict.get("point"))} points</span>' if clipped else ""
                shared_tasks = int(verdict.get("shared_tasks") or 0)
                comparison = chart + f'<span class="paired-copy">{_whole_points(verdict.get("point"))} points <span class="hint">(range {_whole_points(low)} to {_whole_points(high)})</span></span><span class="paired-word">{esc(_plain_direction(verdict.get("direction")))}{f" · {plural(shared_tasks, 'task')} in common" if shared_tasks else ""}</span>{clip_note}'
            except (TypeError, ValueError):
                comparison = '<span class="no-comparison">not compared</span>'
            if speed.get("estimate") is None:
                both_passed = int(speed.get("shared_passed_tasks") or 0)
                if speed.get("unknown_reason") == "fewer than five shared passed tasks":
                    speed_reason = f"only {both_passed} task{'s' if both_passed != 1 else ''} both passed; speed needs 5"
                else:
                    speed_reason = f"{speed.get('unknown_reason') or 'not reported'} · {both_passed} both passed"
                time_html = f'<div class="speed-value"><span class="tag caution">▲ too few tasks</span></div><div class="speed-note">{esc(speed_reason)}</div>'
            else:
                saved = float(speed.get("estimate") or 0)
                saved_word = "faster" if saved < 0 else "slower" if saved > 0 else "same time"
                interval_high, interval_low = speed.get("high"), speed.get("low")
                separated_speed = isinstance(interval_high, (int, float)) and isinstance(interval_low, (int, float)) and (interval_high < 0 or interval_low > 0)
                low_bound = float(interval_low or 0)
                high_bound = float(interval_high or 0)
                both_passed = int(speed.get("shared_passed_tasks") or 0)
                if separated_speed:
                    speed_bounds = sorted(abs(bound) for bound in (low_bound, high_bound))
                    time_html = f'<div class="speed-value">{abs(saved):.0f} s {saved_word} <span class="hint">({speed_bounds[0]:.0f}–{speed_bounds[1]:.0f})</span></div><div class="speed-note">{plural(both_passed, "task")} both passed</div>'
                else:
                    time_html = f'<div class="speed-value">{saved:+.0f} s <span class="hint">({low_bound:+.0f} to {high_bound:+.0f})</span></div><div class="speed-note">too close to call · {plural(both_passed, "task")} both passed</div>'
        else:
            raw_reason = str(row.get("comparison_unknown_reason") or ("different hardware" if resident else "resident unavailable"))
            reason = esc(COMPARISON_REASONS.get(raw_reason, raw_reason))
            comparison = f'<div class="no-comparison">not compared · {reason}</div>'
            time_html = '<div class="speed-note">not compared</div>'
        failure_text = ", ".join(f"{name} ×{count}" for name, count in (row.get("failure_categories_display") or {}).items()) or "none"
        tool_errors = int(row.get("tool_errors") or 0)
        tokens = f"{row['mean_generated_tokens']:,}" if isinstance(row.get("mean_generated_tokens"), int) else "not reported"
        finished = str((row.get("record") or {}).get("finished_at") or "")[:10]
        settings = row.get("display_settings") or (row.get("record") or {}).get("settings") or {}
        timeout = settings.get("timeout_seconds")
        compare_query = query_string({"a": (resident or {}).get("row_id", ""), "b": row.get("row_id", ""), "set": task_set.get("id", ""), "version": task_set.get("version")})
        compare_label = esc(f"Compare {_overview_setup_name(row)} with the running model")
        compare_link = "" if row.get("is_resident") or not verdict else f'<a class="hint" href="/compare?{esc(compare_query)}" aria-label="{compare_label}">⇄</a>'
        grouped.append(f'''<tr class="{('resident-overview-row' if row.get('is_resident') else '')}"><th class="setup-column" scope="row"><div class="setup-cell"><span class="setup-kind {esc(row.get('kind'))}" aria-hidden="true"></span><div><div class="setup-name-row"><a href="/suites/{path_segment(row.get('run_id'))}">{esc(_overview_setup_name(row))}</a>{compare_link}</div><div class="setup-chips">{_overview_chips(row, resident=bool(resident))}</div><div class="setup-meta"><span>{esc(row.get('machine_label'))}</span><span>{int(row.get('task_count') or 0)} × {attempts_each}</span>{'<span>1×</span>' if one_attempt else ''}{f'<span>{esc(finished)}</span>' if finished else ''}{f'<span>{esc(timeout)} s limit</span>' if timeout else ''}</div></div></div></th><td class="rate-column"><div class="rate-line"><strong>{pct(row.get('rate'))}</strong> · {int(row.get('passes') or 0)}/{int(row.get('attempts') or 0)}</div><div class="rate-interval">{pct((row.get('rate_interval') or {}).get('low'))}–{pct((row.get('rate_interval') or {}).get('high'))}</div></td><td class="paired-column" data-mobile-label="Difference from the running model, in points">{comparison}</td><td class="speed-column" data-mobile-label="Time difference">{time_html}</td><td class="tokens-column" data-mobile-label="Tokens"><span class="token-total">{tokens}</span></td><td class="failures-column" data-mobile-label="Failures"><div class="failure-cell">{esc(failure_text)}</div><div class="speed-note">{plural(tool_errors, 'tool error')}</div></td></tr>''')

    options = "".join(f'<option value="{esc(item.get("id"))}"{(" selected" if item.get("id") == task_set.get("id") else "")}>{esc(item.get("id"))} · {plural(int(item.get("record_count") or 0), "result")}</option>' for item in index.task_sets() if item.get("id") not in {"speed-probe", "fit-probe"})
    machine_name = (resident or {}).get("machine_label") if resident else "all recorded hardware"
    other_count = len(data.get("other_machine_rows") or [])
    other_verb = "isn't" if other_count == 1 else "aren't"
    other_hardware_note = "" if not other_count else f"<span>{plural(other_count, 'model')} on other hardware {other_verb} compared</span>"
    body = f'''<header class="overview-head"><div><p class="crumb label">Overview</p><h1>{esc(task_set.get("id") or "Results")} <span class="on">on</span> {esc(machine_name or "recorded hardware")}</h1><p class="sub">Each model below is compared with the one running now, on the tasks both ran on this machine. Ranges are 95% intervals.</p></div><form class="overview-controls" method="get" action="/overview"><label class="field">Task set<select id="overview-set" name="set">{options}</select></label><input id="overview-version" type="hidden" name="version" value="{esc(task_set.get("version") or "")}"><label class="field">Kind<select name="kind"><option value="">All kinds</option><option value="local">Local</option><option value="frontier">Frontier</option><option value="hybrid">Hybrid</option></select></label><label class="field">Sort<select name="sort"><option value="">How it compares</option><option value="tokens">Mean generated tokens</option></select></label><button class="btn" type="submit">Show</button></form></header>{missing}{skipped_html}<section class="overview-reading" aria-labelledby="reading-title"><div><p class="label"{evidence_title("derived")}>Reading</p><h2 id="reading-title">{esc(headline)}</h2><dl class="reading-list">{reading_html}</dl></div>{resident_panel}</section><div class="section-heading"><h2 id="results-title">Other models compared with the one running now</h2></div><div class="overview-table-shell" role="region" aria-labelledby="results-title"><table class="overview-a-table"><caption class="sr-only">Each model on {esc(task_set.get("id") or "the selected task set")}, grouped by how it compares with the running model</caption><thead><tr><th class="setup-column" scope="col">Model<span class="hint" style="display:block;text-transform:none;letter-spacing:0">machine · tasks × attempts · date</span></th><th scope="col"{evidence_title("measured")}>Pass rate<span class="hint" style="display:block;text-transform:none;letter-spacing:0">range: 95% over tasks</span></th><th class="paired-column" scope="col"{evidence_title("derived")}>Difference from the running model, in points<div class="strip-ruler" aria-hidden="true"><span>−100</span><span>−75</span><span>−50</span><span>−25</span><b>0</b><span>+25</span><span>+50</span></div></th><th scope="col">Time difference<span class="hint" style="display:block;text-transform:none;letter-spacing:0">median, tasks both passed</span></th><th scope="col">Tokens<span class="hint" style="display:block;text-transform:none;letter-spacing:0">per attempt</span></th><th scope="col">Failures<span class="hint" style="display:block;text-transform:none;letter-spacing:0">and tool errors</span></th></tr></thead><tbody>{''.join(grouped) or '<tr><td colspan="6">No results for this task set.</td></tr>'}</tbody></table></div><div class="overview-legend"><div class="overview-legend-group"><span>■ local</span><span>point = difference</span><span>solid band = 3 attempts each</span><span>dashed band = 1 attempt</span><span>zero line = same as the running model</span></div>{other_hardware_note}</div><details style="margin-top:30px"><summary>How these numbers are made</summary><p>Ranges are 95% intervals over tasks. If a range crosses zero, we can't tell the two models apart yet.</p><div class="grid"><p class="note"><b>Pass rate.</b> Results with repeated attempts resample whole tasks; 1× results use Wilson intervals. The task is the unit.</p><p class="note"><b>Difference.</b> The model minus the running model, on the tasks both ran on the same hardware. Better or worse means the whole range is on one side of zero; a range that touches zero is too close to call.</p><p class="note"><b>Time.</b> The median gap on tasks both passed. Fewer than five such tasks is marked too few.</p><p class="note"><b>Evidence.</b> Hover a figure to see how it was made: <span class="evidence measured">measured</span> from result files, <span class="evidence derived">derived</span> from them, <span class="evidence inferred">inferred</span> under stated assumptions.</p></div></details><script>var overviewSet=document.getElementById('overview-set'),overviewVersion=document.getElementById('overview-version');overviewSet.addEventListener('change',function(){{overviewVersion.value=''}});</script>'''
    return shell(index, "overview", "Localgauge overview", body, json_url=f"/overview.json?{query}" if query else "/overview.json")


def _attempt_link(index: ViewerIndex, task: Mapping[str, Any], number: int) -> str:
    match = index.task_runs.get(str(task.get("result_run_id")))
    if not match:
        return '<span class="pf" aria-label="record missing">?</span>'
    attempt = next((a for a in match["attempts"] if a.get("attempt") == number), {})
    passed = attempt.get("pass") is True
    return f'<a class="pf {"pass" if passed else "fail"}" href="/runs/{path_segment(match["run_id"])}/attempts/{number}" aria-label="Attempt {number}: {"passed" if passed else "failed"}">{"P" if passed else "F"}</a>'


def _duration(seconds: object) -> str:
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "no time estimate"
    minutes = max(1, round(float(seconds) / 60))
    hours, remainder = divmod(minutes, 60)
    if hours:
        return f"about {hours} h {remainder:02d} min" if remainder else f"about {hours} h"
    return f"about {remainder} min"


def _elapsed(seconds: object) -> str:
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "waiting"
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes = round(float(seconds) / 60)
    hours, remainder = divmod(minutes, 60)
    return f"{hours} h {remainder:02d} min" if hours else f"{remainder} min"


def _bench_queue_rows(
    runs: Sequence[Mapping[str, Any]],
    preset_estimates: Mapping[str, str] | None = None,
    resident_label: str = "the running model",
) -> str:
    if not runs:
        return '<tr><td colspan="5">Nothing queued. Pick a benchmark above.</td></tr>'
    rows = []
    for run in runs:
        state = str(run.get("state") or "queued")
        timing = _elapsed(run.get("elapsed_seconds"))
        progress = ""
        if run.get("attempts_total"):
            progress = f" · {int(run.get('attempts_done') or 0)}/{int(run['attempts_total'])}"
        action = ""
        if state == "running":
            action = f'<button class="btn stop danger" type="button" data-stop="{esc(run.get("id"))}">Stop</button>'
        elif state == "queued":
            run_label = esc(run.get("label") or run.get("preset_id") or "queued run")
            setup_label = esc(run.get("setup_label") or resident_label)
            estimate = esc((preset_estimates or {}).get(str(run.get("preset_id")), "no time estimate"))
            action = f'<button class="btn" type="button" data-remove="{esc(run.get("id"))}">Remove…</button><div class="inline-confirm" hidden><p>Remove {run_label} on {setup_label} ({estimate}) from the queue? It hasn\'t started.</p><div class="action-buttons"><button class="btn" type="button" data-cancel>Keep queued</button><button class="btn danger" type="button" data-confirm-remove="{esc(run.get("id"))}">Remove {run_label}</button></div></div>'
        elif state in {"failed", "stopped", "done"}:
            failure = f'<span class="run-error bad">✕ {esc(run.get("error"))}</span> ' if run.get("error") else ""
            action = f'{failure}<a class="btn" href="{esc(run.get("log_url"))}">Log</a>'
        rows.append(f'<tr data-run-id="{esc(run.get("id"))}"><td>{esc(run.get("label") or run.get("preset_id"))}</td><td>{esc(run.get("setup_label") or resident_label)}</td><td><span class="tag">{esc(state)}{esc(progress)}</span></td><td class="r mono">{esc(timing)}</td><td class="r">{action}</td></tr>')
    return "".join(rows)


def render_bench(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    endpoint = data.get("endpoint") or {}
    resident = data.get("resident") or {}
    settings = resident.get("settings") or {}
    status = "● up" if endpoint.get("reachable") else "✕ down"
    endpoint_text = f"Server {esc(endpoint.get('display_url') or endpoint.get('base_url') or 'address not reported')} · {status}"
    if endpoint.get("slots") is not None:
        endpoint_text += f" · {plural(int(endpoint['slots']), 'request')} at a time"
    status_class = "good" if endpoint.get("reachable") else "bad"
    retry = '' if endpoint.get("reachable") else '<button class="btn" type="button" data-retry>Retry now</button>'
    chip_items = []
    slots = endpoint.get("slots") or settings.get("slots")
    context = resident.get("context")
    context_label = f"{int(context) // 1024}K context" if isinstance(context, int) and context % 1024 == 0 else f"{context} context" if context else "context not reported"
    if slots is not None:
        chip_items.append(f'<span class="tag">{int(slots)} slot{"s" if slots != 1 else ""} × {esc(context_label)}</span>')
    elif context:
        chip_items.append(f'<span class="tag">{esc(context_label)}</span>')
    for label, value in (("KV", settings.get("kv_type_k")), ("CPU-MoE", settings.get("cpu_moe"))):
        if value is not None:
            chip_items.append(f'<span class="tag">{esc(label)} {esc(value)}</span>')
    if "draft" in settings:
        draft = "no draft model" if settings.get("draft") is None or settings.get("draft") == 0 else f"draft {settings.get('draft')}"
        chip_items.append(f'<span class="tag">{esc(draft)}</span>')
    if settings.get("build"):
        chip_items.append(f'<span class="tag">llama.cpp {esc(settings.get("build"))}</span>')
    result_text = []
    for row in resident.get("results") or []:
        task_set = row.get("task_set") or {}
        interval = row.get("rate_interval") or {}
        result_text.append(f'<span class="mono">{esc(task_set.get("id"))} <b>{pct(row.get("rate"))}</b> · {int(row.get("passes") or 0)}/{int(row.get("attempts") or 0)} · {pct(interval.get("low"))}–{pct(interval.get("high"))}</span>')
    results_html = " &nbsp; ".join(result_text) or '<span class="hint">No results yet for this model.</span>'
    enabled = bool(data.get("controls_enabled")) and bool(endpoint.get("reachable")) and endpoint.get("slots") == 1
    reason = data.get("control_reason") or endpoint.get("reason") or "the server must be up and take 1 request at a time"
    preset_buttons = []
    for preset in data.get("presets") or []:
        duration = _duration(preset.get("estimated_seconds"))
        estimate = f'<span class="mono hint"{evidence_title("inferred")}>{esc(duration)}</span>' if preset.get("estimated_seconds") is not None else '<span class="hint">no time estimate</span>'
        preset_id = esc(preset.get("id"))
        preset_label = esc(preset.get("label"))
        resident_label = esc(resident.get("label") or "the running model")
        attempts = int(preset.get("attempts") or 1)
        tasks = int(preset.get("fixtures_total") or 0)
        size = f"{plural(tasks, 'task')} × {attempts}" if tasks else f"{attempts}×"
        when = f"{duration[:1].upper()}{duration[1:]}" if preset.get("estimated_seconds") is not None else "No time estimate"
        preset_buttons.append(f'<div class="preset-action"><button class="btn" type="button" data-preset="{preset_id}"{(" disabled" if not enabled else "")}>{preset_label} · {esc(size)} · {estimate}</button><div class="inline-confirm" hidden><p>Run {preset_label} on {resident_label}? {esc(when)}, starting after any run already queued.</p><div class="action-buttons"><button class="btn" type="button" data-cancel>Cancel</button><button class="btn" type="button" data-confirm-preset="{preset_id}">Run {preset_label}</button></div></div></div>')
    control_note = "" if enabled else f'<p class="hint"><span class="bad">✕ Run control is off:</span> {esc(reason)}.</p>'
    other_rows = []
    for row in data.get("other_setups") or []:
        interval = row.get("rate_interval") or {}
        rate = f"{pct(row.get('rate'))} · {int(row.get('passes') or 0)}/{int(row.get('attempts') or 0)} · {pct(interval.get('low'))}–{pct(interval.get('high'))}" if row.get("attempts") else "not run"
        command = row.get("server_command")
        copy = f'<button class="btn" type="button" data-copy="{esc(command)}">Copy server command</button>' if command else '<span class="hint">no command saved</span>'
        slots = row.get("slots")
        concurrency = row.get("concurrency")
        execution = "slot count not reported"
        if isinstance(slots, int):
            execution = f"{slots} slot{'s' if slots != 1 else ''}"
        if isinstance(concurrency, int) and concurrency > 1:
            execution += f" · concurrency {concurrency}"
        suite_record = index.suites.get(str(row.get("run_id"))) or {}
        machine = str(row.get("machine_label") or "")
        details = [part for part in label_details(row.get("label")) if part != machine]
        setup_detail = f'<br><span class="hint mono">{esc(" · ".join([*details, execution, machine]))}</span>'
        title = model_title(suite_record.get("setup") or {}) if suite_record else str(row.get("label") or "")
        other_rows.append(f'<tr><td><a href="/suites/{path_segment(row.get("run_id"))}">{esc(title)}</a>{setup_detail}</td><td class="mono">{esc(row.get("context") or "not reported")}</td><td class="mono">{esc(row.get("kv_type") or "not reported")}</td><td class="r mono">{esc(row.get("cpu_moe") if row.get("cpu_moe") is not None else "not reported")}</td><td class="mono">{esc(rate)}</td><td>{copy}</td></tr>')
    recent_rows = []
    for task in sorted(data.get("recent_tasks") or [], key=lambda item: str(item.get("task") or "")):
        attempts = int(task.get("attempts") or 0)
        badges = []
        task_record = index.task_runs.get(str(task.get("result_run_id")))
        for number in range(1, attempts + 1):
            badges.append(_attempt_link(index, task, number) if task_record else '<span class="pf">?</span>')
        failures = _failure_text(task.get("failure_categories") or {})
        recent_rows.append(f'<tr><td class="mono"><a href="/runs/{path_segment(task.get("result_run_id") or "")}/attempts/1">{esc(task.get("task"))}</a></td><td>{"".join(badges)} <span class="mono">{int(task.get("passes") or 0)}/{attempts}</span></td><td class="r mono">{seconds(task.get("mean_seconds"))}</td><td>{esc(failures)}</td></tr>')
    token = esc(data.get("control_token") or "")
    preset_estimates = {
        str(preset.get("id")): _duration(preset.get("estimated_seconds"))
        if preset.get("estimated_seconds") is not None else "no time estimate"
        for preset in data.get("presets") or []
    }
    queue_rows = _bench_queue_rows(data.get("runs") or [], preset_estimates, str(resident.get("label") or "the running model"))
    preset_estimates_json = esc(json.dumps(preset_estimates, separators=(",", ":")))
    body = f'''<div class="bench" data-control-token="{token}" data-resident-id="{esc(resident.get('setup_id') or '')}" data-resident-label="{esc(resident.get('label') or '')}" data-preset-estimates="{preset_estimates_json}"><header class="bench-head"><div><h1 class="h1">Localgauge bench</h1><p class="sub">Run a fixed benchmark against the model that's loaded now. Runs queue one at a time.</p></div><div class="controls"><p role="status" class="mono {status_class}">{endpoint_text}</p>{retry}</div></header>
<section class="panel resident-panel" aria-labelledby="resident-title"><div><h2 class="h2" id="resident-title">Running now: {esc(resident.get("label") or "not recognised")}</h2><p class="controls chip-row">{''.join(chip_items) or '<span class="hint">No server settings reported.</span>'}</p><p>{results_html}</p></div><div><span class="hint">Run a benchmark</span><div class="controls">{"".join(preset_buttons)}</div>{control_note}</div></section>
<section><div class="controls spread"><h2 class="h2">Other models</h2><p class="hint">To benchmark one, start its server yourself (copy the command where we have it), then come back.</p></div><div class="panel table-wrap"><table class="data"><caption class="hint">Local models with their latest result and saved server command.</caption><thead><tr><th>Model</th><th>Context</th><th>KV</th><th class="r">CPU-MoE</th><th>Latest result</th><th>Action</th></tr></thead><tbody>{''.join(other_rows) or '<tr><td colspan="6">No other local models with results.</td></tr>'}</tbody></table></div></section>
<section aria-live="polite"><div class="controls spread"><h2 class="h2">Queue</h2><span class="hint">updates live</span></div><div class="panel table-wrap" id="queue-region"><table class="data"><thead><tr><th>Run</th><th>Model</th><th>State</th><th class="r">Time</th><th>Actions</th></tr></thead><tbody id="queue-rows">{queue_rows}</tbody></table></div><p class="note">Stop ends the benchmark only. The model server keeps running.</p><p id="bench-message" role="status" class="hint"></p></section>
<section><h2 class="h2">Recent results · {esc(resident.get("label") or "running model")}</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Task</th><th>Attempts</th><th class="r">Mean time</th><th>Failures</th></tr></thead><tbody>{''.join(recent_rows) or '<tr><td colspan="4">No finished benchmark runs for this model yet.</td></tr>'}</tbody></table></div></section></div>
<script>
(function(){{
 const root=document.querySelector('.bench');const token=root.dataset.controlToken;const message=document.getElementById('bench-message');const presetEstimates=JSON.parse(root.dataset.presetEstimates||'{{}}');
 function post(path,payload){{message.className='hint';message.textContent='Working…';return fetch(path,{{method:'POST',headers:{{'Content-Type':'application/json','X-Localgauge-Token':token}},body:JSON.stringify(payload)}}).then(async r=>{{const data=await r.json();if(!r.ok)throw new Error(data.error||r.statusText);message.textContent='Updated.';return data}}).catch(e=>{{message.className='bad';message.textContent='✕ '+e.message;throw e}})}}
 document.addEventListener('click',function(event){{if(event.target.closest('[data-retry]')){{location.reload();return}}const preset=event.target.closest('[data-preset]');if(preset){{preset.nextElementSibling.hidden=false;return}}const confirmPreset=event.target.closest('[data-confirm-preset]');if(confirmPreset){{confirmPreset.disabled=true;const panel=confirmPreset.closest('.inline-confirm');panel.querySelectorAll('button').forEach(button=>{{button.disabled=true}});fetch('/bench.json').then(r=>r.json()).then(data=>{{const current=data.resident||{{}};if(!data.endpoint||data.endpoint.reachable!==true||data.endpoint.slots!==1||String(current.setup_id||'')!==root.dataset.residentId||String(current.label||'')!==root.dataset.residentLabel)throw new Error('The running model changed or the server went away. Check this page before running.');return post('/queue_run',{{preset_id:confirmPreset.dataset.confirmPreset}})}}).then(()=>{{panel.hidden=true;return refresh()}}).catch(e=>{{message.className='bad';message.textContent='✕ '+e.message;panel.hidden=true;return refresh()}}).finally(()=>{{panel.querySelectorAll('button').forEach(button=>{{button.disabled=false}})}});return}}const stop=event.target.closest('[data-stop]');if(stop){{post('/stop_run',{{run_id:stop.dataset.stop}}).then(refresh);return}}const remove=event.target.closest('[data-remove]');if(remove){{remove.nextElementSibling.hidden=false;return}}const confirmRemove=event.target.closest('[data-confirm-remove]');if(confirmRemove){{post('/remove_run',{{run_id:confirmRemove.dataset.confirmRemove}}).then(refresh);return}}const cancel=event.target.closest('[data-cancel]');if(cancel){{cancel.closest('.inline-confirm').hidden=true;return}}const copy=event.target.closest('[data-copy]');if(copy){{navigator.clipboard.writeText(copy.dataset.copy).then(function(){{const old=copy.textContent;copy.textContent='Copied';setTimeout(function(){{copy.textContent=old}},2000)}}).catch(function(){{message.textContent='Couldn\\'t copy. The command is in the page source.'}})}}}});
 function elapsed(seconds){{if(seconds==null)return 'waiting';if(seconds<60)return seconds.toFixed(1)+' s';const minutes=Math.round(seconds/60);const hours=Math.floor(minutes/60);return hours?hours+' h '+String(minutes%60).padStart(2,'0')+' min':minutes+' min'}}
 function textCell(text,className){{const td=document.createElement('td');td.textContent=text;if(className)td.className=className;return td}}
 function renderRun(run){{const tr=document.createElement('tr');tr.append(textCell(run.label||run.preset_id),textCell(run.setup_label||root.dataset.residentLabel||'the running model'));const progress=run.attempts_total?' · '+(run.attempts_done||0)+'/'+run.attempts_total:'';const state=textCell((run.state||'queued')+progress);tr.append(state);tr.append(textCell(elapsed(run.elapsed_seconds),'r mono'));const actions=document.createElement('td');actions.className='r';if(run.state==='queued'){{const b=document.createElement('button');b.className='btn';b.type='button';b.dataset.remove=run.id;b.textContent='Remove…';const c=document.createElement('div');c.className='inline-confirm';c.hidden=true;const p=document.createElement('p');p.textContent='Remove '+(run.label||run.preset_id)+' on '+(run.setup_label||root.dataset.residentLabel||'the running model')+' ('+(presetEstimates[run.preset_id]||'no time estimate')+') from the queue? It hasn\\'t started.';const cancel=document.createElement('button');cancel.className='btn';cancel.type='button';cancel.dataset.cancel='';cancel.textContent='Keep queued';const confirm=document.createElement('button');confirm.className='btn danger';confirm.type='button';confirm.dataset.confirmRemove=run.id;confirm.textContent='Remove '+(run.label||run.preset_id);c.append(p,cancel,confirm);actions.append(b,c)}}else if(run.state==='running'){{const b=document.createElement('button');b.className='btn danger';b.type='button';b.dataset.stop=run.id;b.textContent='Stop';actions.append(b)}}else if(['failed','stopped','done'].includes(run.state)){{if(run.error){{const error=document.createElement('span');error.className='run-error bad';error.textContent='✕ '+run.error+' ';actions.append(error)}}if(run.log_url){{const log=document.createElement('a');log.className='btn';log.href=run.log_url;log.textContent='Log';actions.append(log)}}}}tr.append(actions);return tr}}
 function queueSignature(runs){{return JSON.stringify((runs||[]).map(run=>[run.id,run.state]))}}
 function refresh(){{return fetch('/run_status').then(r=>r.json()).then(data=>{{const body=document.getElementById('queue-rows');const signature=queueSignature(data.runs);const focused=document.activeElement&&body.contains(document.activeElement);const confirming=body.querySelector('.inline-confirm:not([hidden])');if(!body.dataset.queueSignature&&confirming&&confirming.querySelector('[data-confirm-remove]')){{const runId=confirming.querySelector('[data-confirm-remove]').dataset.confirmRemove;const current=(data.runs||[]).find(run=>run.id===runId);if(current&&current.state==='queued'){{body.dataset.queueSignature=signature;return}}}}if(signature===body.dataset.queueSignature&&(focused||confirming))return;body.dataset.queueSignature=signature;body.replaceChildren();if(!data.runs||!data.runs.length){{const tr=document.createElement('tr');const td=document.createElement('td');td.colSpan=5;td.textContent='Nothing queued. Pick a benchmark above.';tr.append(td);body.append(tr)}}else data.runs.forEach(run=>body.append(renderRun(run)))}})}}
 setInterval(refresh,2000);
}})();
</script>'''
    running = next((run for run in data.get("runs") or [] if run.get("state") == "running"), None)
    run_summary = f"Running {running.get('label') or 'suite'}" if running else None
    return shell(index, "bench", "Localgauge bench", body, json_url="/bench.json", run_summary=run_summary)


def render_suite(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    record = data["record"]
    task_rows = []
    for task in sorted(data["tasks"], key=lambda item: (item["attempts"] - item["passes"], item["task"]), reverse=True):
        attempt_count = task.get("attempts", 0)
        badges = "".join(_attempt_link(index, task, number) for number in range(1, attempt_count + 1))
        failures = _failure_text(task.get("failure_categories") or {})
        task_rows.append(f"<tr><td><span class=\"mono\">{esc(task['task'])}</span></td><td>{esc(task.get('language'))}</td><td>{badges}</td><td>{task['passes']}/{task['attempts']}</td><td class=\"r mono\">{seconds(task.get('mean_seconds'))}</td><td class=\"r mono\">{esc(task.get('generated_tokens'))}</td><td class=\"r mono\">{task.get('tool_errors')}</td><td>{esc(failures)}</td></tr>")
    languages = []
    for language in sorted({task.get("language") for task in data["tasks"] if task.get("language")}):
        language_tasks = [task for task in data["tasks"] if task.get("language") == language]
        passes = sum(task["passes"] for task in language_tasks)
        attempts = sum(task["attempts"] for task in language_tasks)
        mean_seconds = sum(float(task.get("mean_seconds") or 0) for task in language_tasks) / len(language_tasks)
        tool_errors = sum(int(task.get("tool_errors") or 0) for task in language_tasks)
        languages.append(f"<tr><td>{esc(language)}</td><td class=\"mono\">{pct(passes / attempts if attempts else None)} · {passes}/{attempts}</td><td class=\"r mono\">{seconds(mean_seconds)}</td><td class=\"r mono\">{tool_errors}</td></tr>")
    failure_text = _failure_text((record.get("overall") or {}).get("failure_categories") or {})
    skipped = "".join(f"<li><span class=\"mono\">{esc(row.get('task'))}</span>: {esc(row.get('reason'))}</li>" for row in record.get("skipped_tasks") or ())
    if skipped:
        skipped = f'<section><h2 class="h2">Skipped tasks</h2><p class="hint">Not counted as a pass or a fail.</p><ul>{skipped}</ul></section>'
    setup = record.get("setup") or {}
    machine_id = record.get("machine_id")
    machine_link = f'<a href="/machines/{path_segment(machine_id)}">{esc(machine_id)}</a>' if machine_id else "not reported"
    body = f"""<nav class="hint"><a href="/overview?set={esc((record.get('task_set') or {}).get('id'))}">Overview</a> / Suites / {esc(data['run_id'])}</nav><header><h1 class="h1">Localgauge suite: {esc(model_title(setup))}</h1><p class="sub">{esc(setup.get('model'))} · {esc((record.get('task_set') or {}).get('id'))} · {machine_link}{(' · ' + esc(str(record.get('finished_at'))[:10])) if record.get('finished_at') else ''}</p><div><span class="tag">{len(data['tasks'])} tasks</span> <span class="tag">{data.get('attempts')} attempts</span> <span class="tag">run {esc(data['run_id'])}</span></div></header><section class="grid"><div class="panel pad"{evidence_title("derived")}><span class="hint">Pass rate</span><h2 class="mono">{_rate_text(data)}</h2><p class="hint">Passes / attempts, then the 95% range over tasks.</p></div><div class="panel pad"{evidence_title("measured")}><span class="hint">Time</span><h2 class="mono">{seconds((record.get('overall') or {}).get('mean_wall_seconds') if data.get('attempts') else None)}</h2><p class="hint">Average time per attempt, failures included.</p></div><div class="panel pad"{evidence_title("measured")}><span class="hint">Failures</span><h2>{esc(failure_text)}</h2></div></section><section><h2 class="h2">By language</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Language</th><th>Pass rate</th><th class="r">Mean time</th><th class="r">Tool errors</th></tr></thead><tbody>{''.join(languages) or '<tr><td colspan="4">No language summary reported.</td></tr>'}</tbody></table></div></section><section><h2 class="h2">Per task</h2><div class="panel table-wrap"><table class="data"><caption class="hint">Fewest passes first. Click P or F to open that attempt.</caption><thead><tr><th>Task</th><th>Language</th><th>Attempts</th><th>Passed</th><th class="r">Mean time</th><th class="r">Generated tokens</th><th class="r">Tool errors</th><th>Failures</th></tr></thead><tbody>{''.join(task_rows)}</tbody></table></div></section><details><summary>Missing attempts</summary><p class="note">A “?” means that attempt's record is missing. It isn't counted, and it isn't shown as a failure.</p></details>{skipped}"""
    return shell(index, "suite", "Localgauge suite", body, json_url=f"/suites/{path_segment(data['run_id'])}.json")


def render_attempt(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    record, attempt, timing = data["record"], data["attempt"], data["timing"]
    verification = attempt.get("verification") or {}
    metrics = attempt.get("metrics") or {}
    missing = "This is a held-out task, so its {} isn't shown here." if record.get("held_out") else "No {} was reported for this attempt."
    diff = verification.get("git_diff") or missing.format("diff")
    request_rows = []
    for number, request in enumerate(metrics.get("server_requests", []), 1):
        payload = request.get("payload") or {}
        timings = payload.get("timings") or {}
        request_rows.append(f"<tr><td>{number}</td><td>{esc(request.get('response_status', request.get('status')))}</td><td class=\"r mono\">{seconds(request.get('wall_seconds'))}</td><td class=\"r mono\">{seconds(request.get('ttft_seconds'))}</td><td class=\"r mono\">{_ms_seconds(timings.get('prompt_ms'))}</td><td class=\"r mono\">{_ms_seconds(timings.get('predicted_ms'))}</td></tr>")
    if timing.get("reported"):
        wall = float(timing.get("wall_seconds") or 1) or 1.0
        prompt_width = min(100.0, float(timing.get("prompt_seconds") or 0) / wall * 100)
        predicted_width = min(100.0 - prompt_width, float(timing.get("predicted_seconds") or 0) / wall * 100)
        other_width = max(0.0, 100.0 - prompt_width - predicted_width)
        timing_html = f"""<div class="timing" aria-label="Timing breakdown"><span class="prompt" style="width:{prompt_width:.2f}%"></span><span class="predicted" style="width:{predicted_width:.2f}%"></span><span class="other" style="width:{other_width:.2f}%"></span></div><p class="mono">Reading prompt {seconds(timing['prompt_seconds'])} · writing {seconds(timing['predicted_seconds'])} · tools and other {seconds(timing['unexplained_seconds'])}</p><p class="hint">Total {seconds(timing['wall_seconds'])}. Reading and writing add up the model server's own timings; the rest is tools and harness time.</p>"""
    else:
        timing_html = f'<p class="panel pad">{esc(timing.get("method"))}</p>'
    test_blocks = []
    for name, result in sorted(verification.items()):
        if not isinstance(result, Mapping) or not ({"returncode", "stdout", "stderr"} & set(result)):
            continue
        state = "passed" if result.get("pass") is True or result.get("returncode") == 0 else "failed"
        output = str(result.get("stdout") or result.get("stderr") or "no captured output")
        test_blocks.append(f'<details><summary>{esc(name)} · {state} · show output</summary><pre class="panel pad mono">{esc(output)}</pre></details>')
    if not test_blocks:
        test_blocks.append(f'<p class="hint">{missing.format("independent test output")}</p>')
    criteria = verification.get("failing_criteria") or []
    verdict_items = [
        ("Outcome", "passed" if attempt.get("pass") else "failed"),
        ("Why", _plain_failure(attempt.get("failure_category")).lower() if attempt.get("failure_category") else "none"),
        ("Failed checks", ", ".join(CRITERIA_WORDS.get(str(item), str(item).replace("_", " ")) for item in criteria) or "none"),
        ("Tests", "modified" if verification.get("test_hash_mismatches") else "not modified"),
        ("Files changed outside the task", ", ".join(verification.get("out_of_scope_paths") or ()) or "none"),
    ]
    verdict_html = "".join(f"<dt>{esc(label)}</dt><dd>{esc(value)}</dd>" for label, value in verdict_items)
    tool_rows = "".join(f"<tr><td class=\"mono\">{esc(name)}</td><td class=\"r mono\">{esc(count)}</td></tr>" for name, count in sorted((attempt.get("tools_by_name") or {}).items()))
    attempts = sorted(item.get("attempt") for item in record.get("attempts", []) if isinstance(item.get("attempt"), int))
    attempt_nav = "".join(f'<a class="btn{(" current" if number == attempt.get("attempt") else "")}" href="/runs/{path_segment(record["run_id"])}/attempts/{number}"{(" aria-current=\"page\"" if number == attempt.get("attempt") else "")}>{"P" if next((item.get("pass") for item in record["attempts"] if item.get("attempt") == number), None) else "F"} · Attempt {number}</a>' for number in attempts)
    suite_link = next((f'/suites/{path_segment(summary["run_id"])}' for summary in index.suites.values() if any(record["run_id"] == Path(str(task.get("result") or "")).stem for task in summary.get("tasks", []))), "/overview")
    machine = index.machines.get(record.get("machine_id")) or {}
    generated_tokens = (attempt.get("metrics") or {}).get("generated_tokens")
    max_tokens = attempt.get("max_tokens") or record.get("settings", {}).get("max_tokens")
    token_note = ""
    if isinstance(generated_tokens, (int, float)) and isinstance(max_tokens, (int, float)):
        token_note = f'<p class="token-note">Tokens generated {int(generated_tokens):,} total; {int(max_tokens):,} max per request</p>'
    failure_chip = _plain_failure(attempt.get("failure_category")) if attempt.get("failure_category") else ""
    body = f"""<nav class="hint"><a href="{suite_link}">Suite</a> / {esc(record.get('task'))} / attempt {attempt.get('attempt')}</nav><header><div class="controls"><div><h1 class="h1">Localgauge attempt: <span class="mono">{esc(record.get('task'))}</span></h1><p class="sub">{esc(record.get('setup', {}).get('model'))} · attempt {attempt.get('attempt')} of {len(attempts)} · {seconds(attempt.get('elapsed_wall_seconds'))}</p>{token_note}</div><span class="tag {('good' if attempt.get('pass') else 'bad')}">{'✓ pass' if attempt.get('pass') else '✕ fail'}{(' · ' + esc(failure_chip)) if failure_chip else ''}</span></div><nav class="controls" aria-label="Attempts">{attempt_nav}</nav></header><section class="verdict"><div class="panel pad"><h2 class="h2"{evidence_title("measured")}>Result</h2><dl class="mono">{verdict_html}</dl></div><div class="panel pad"><h2 class="h2">Per-request timing</h2>{timing_html}</div></section><section><h2 class="h2">Independent verification</h2>{''.join(test_blocks)}</section><section><h2 class="h2">Diff</h2><pre class="panel pad mono">{esc(diff)}</pre></section><section><h2 class="h2">Tool calls</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>Tool</th><th class="r">Calls</th></tr></thead><tbody>{tool_rows or '<tr><td colspan="2">No tool calls reported.</td></tr>'}</tbody></table></div><p class="hint">{plural(int(attempt.get('tool_errors') or 0), 'tool error')}.</p></section><section><h2 class="h2">Model requests</h2><div class="panel table-wrap"><table class="data"><thead><tr><th>#</th><th>Status</th><th class="r">Time</th><th class="r">First token</th><th class="r">Prompt s</th><th class="r">Writing s</th></tr></thead><tbody>{''.join(request_rows) or '<tr><td colspan="6">No request timings reported.</td></tr>'}</tbody></table></div></section><aside class="panel pad"><h2 class="h3">Ran on</h2><p class="mono">{esc(machine.get('gpu') or machine.get('name') or record.get('machine_id') or 'not reported')}</p></aside>"""
    return shell(index, "suite", "Localgauge attempt", body, json_url=f"/runs/{path_segment(record['run_id'])}/attempts/{attempt.get('attempt')}.json")


def render_compare(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    left, right = data.get("a") or {}, data.get("b") or {}
    verdict = data.get("verdict") or {}
    task_set_id = (data.get("task_set") or {}).get("id", "polyglot-10")
    available = index.overview(
        task_set_id, version=(data.get("task_set") or {}).get("version")
    ).get("rows", [])
    left_options = "".join(f'<option value="{esc(row["row_id"])}"{(" selected" if row.get("row_id") == left.get("row_id") else "")}>{esc(row["label"])}</option>' for row in available)
    right_options = "".join(f'<option value="{esc(row["row_id"])}"{(" selected" if row.get("row_id") == right.get("row_id") else "")}>{esc(row["label"])}</option>' for row in available)
    task_rows = sorted(data.get("tasks", []), key=lambda item: (item["a"].get("passes") / item["a"].get("attempts", 1) == item["b"].get("passes") / item["b"].get("attempts", 1), item["task"]))
    same_sandbox = sandbox_name(left.get("record") or {}) == sandbox_name(right.get("record") or {})
    tasks = []
    for item in task_rows:
        difference = item["b"]["passes"] / item["b"]["attempts"] - item["a"]["passes"] / item["a"]["attempts"]
        tasks.append(f"<tr><td class=\"mono\">{esc(item['task'])}</td><td>{esc(item['a'].get('language'))}</td><td>{''.join(_attempt_link(index, item['a'], number) for number in range(1, item['a']['attempts'] + 1))}</td><td class=\"r mono\">{seconds(item['a'].get('mean_seconds'))}</td><td>{''.join(_attempt_link(index, item['b'], number) for number in range(1, item['b']['attempts'] + 1))}</td><td class=\"r mono\">{seconds(item['b'].get('mean_seconds'))}</td><td class=\"mono\">{_signed_points(difference) + ' · ' if same_sandbox else ''}A {item['a']['passes']}/{item['a']['attempts']}, B {item['b']['passes']}/{item['b']['attempts']}</td></tr>")
    interval = verdict.get("interval") or {}
    direction = verdict.get("direction")
    if data.get("status") == "no_results":
        headline = "No result set is available for comparison"
    elif data.get("status") == "too_few_shared_tasks":
        headline = f"Too few tasks in common to compare ({len(data.get('tasks', []))}; need 5)"
    elif data.get("status") == "same_setup":
        headline = "Choose two different models"
    elif data.get("status") == "different_machines":
        headline = "These ran on different machines, so pass rate and speed aren't compared"
    elif data.get("status") == "different_sandboxes":
        headline = "Their tasks ran in different sandboxes, so pass rate and speed aren't compared"
    elif data.get("status") == "no_shared_tasks":
        headline = "These models have no task in common"
    else:
        comparison_words = {
            "b_better": "B is better",
            "a_better": "B is worse",
            "indistinguishable": "too close to call",
        }.get(str(direction), "not compared")
        headline = f"Pass rate: {comparison_words} ({_b_range_words(interval.get('low'), interval.get('high'))})"
    speed = verdict.get("speed_gap_seconds") or {}
    if data.get("status") == "different_machines":
        speed_text = '<b>Speed:</b> not compared across different hardware'
    elif data.get("status") == "different_sandboxes":
        speed_text = '<b>Speed:</b> not compared across different sandboxes'
    elif speed.get("estimate") is None:
        speed_reason = "need 5" if speed.get("unknown_reason") == "fewer than five shared passed tasks" else str(speed.get("unknown_reason") or "not reported")
        speed_text = f"<b>Speed:</b> <span class=\"tag caution\">▲ not enough tasks both passed</span> {esc(speed_reason)}"
    else:
        estimate = float(speed.get("estimate"))
        if estimate < 0:
            speed_words = f"B is faster, median {abs(estimate):.0f} s less per task both passed"
        elif estimate > 0:
            speed_words = f"B is slower, median {estimate:.0f} s more per task both passed"
        else:
            speed_words = "B and A have the same median time on tasks both passed"
        speed_low = float(speed.get("low"))
        speed_high = float(speed.get("high"))
        separated = speed_low < 0 and speed_high < 0 or speed_low > 0 and speed_high > 0
        if separated:
            lower = min(abs(speed_low), abs(speed_high))
            upper = max(abs(speed_low), abs(speed_high))
            speed_interval = f"{lower:.0f} to {upper:.0f} s {'less' if estimate < 0 else 'more'}"
        else:
            speed_interval = f"{speed_low:+.0f} to {speed_high:+.0f} s"
            speed_words = f"too close to call; median difference {estimate:+.0f} s"
        speed_text = f'<b>Speed:</b> {speed_words} ({speed_interval}; {plural(int(speed.get("shared_passed_tasks") or 0), "task")})'
    left_setup, right_setup = left.get("setup") or {}, right.get("setup") or {}
    differences = [
        ("Model", left_setup.get("model"), right_setup.get("model")),
        ("Context", left_setup.get("context"), right_setup.get("context")),
        ("Profile", left_setup.get("profile"), right_setup.get("profile")),
        ("Sampling", json.dumps(left_setup.get("sampling") or {}, sort_keys=True), json.dumps(right_setup.get("sampling") or {}, sort_keys=True)),
        ("Attempts per task", left.get("attempts", 0) // max(1, left.get("task_count", 0)), right.get("attempts", 0) // max(1, right.get("task_count", 0))),
        ("Machine", left.get("machine_id"), right.get("machine_id")),
        ("Sandbox", sandbox_name(left.get("record") or {}), sandbox_name(right.get("record") or {})),
    ]
    settings = "".join(f"<tr><td>{esc(label)}</td><td class=\"mono\">{esc(a)}</td><td class=\"mono\">{esc(b)}</td></tr>" for label, a, b in differences if a != b)
    task_version = (data.get("task_set") or {}).get("version")
    swap = query_string({"a": right.get("row_id", ""), "b": left.get("row_id", ""), "set": task_set_id, "version": task_version})
    body = f"""<header><h1 class="h1">Localgauge compare</h1><p class="sub">Compared on the tasks both models ran.</p></header><form class="controls" method="get"><label class="field">Model A<select name="a">{left_options}</select></label><a class="btn" href="/compare?{esc(swap)}" aria-label="Swap models">⇄ Swap</a><label class="field">Model B<select name="b">{right_options}</select></label><label class="field">Task set<select name="set"><option value="{esc(task_set_id)}">{esc(task_set_id)}</option></select></label><input type="hidden" name="version" value="{esc(task_version or '')}"><button class="btn" type="submit"{(' disabled' if left.get('row_id') == right.get('row_id') else '')}>Compare</button></form><section class="verdict"><div><h2 class="h2"{evidence_title("derived")}>{esc(headline)}</h2>{_interval_strip(interval, verdict.get('point'), ruler=True) if verdict else ''}<p>{speed_text}</p></div><div><p><span class="tag">A · {esc(left.get('kind'))}</span> <b>{esc(left.get('label'))}</b><br>{_rate_text(left)}</p><p><span class="tag">B · {esc(right.get('kind'))}</span> <b>{esc(right.get('label'))}</b><br>{_rate_text(right)}</p></div></section><section><h2 class="h2">Per task</h2><div class="panel table-wrap"><table class="data compare-table"><caption class="hint">Tasks with different results first. Click P or F to open that attempt.</caption><thead><tr><th>Task</th><th>Source</th><th>A attempts</th><th class="r">A mean</th><th>B attempts</th><th class="r">B mean</th><th>Difference</th></tr></thead><tbody>{''.join(tasks) or '<tr><td colspan="7">No tasks in common.</td></tr>'}</tbody></table></div></section><section><h2 class="h2">Settings that differ</h2><div class="panel table-wrap"><table class="data compare-table"><thead><tr><th>Setting</th><th>A</th><th>B</th></tr></thead><tbody>{settings or '<tr><td colspan="3">No settings differ.</td></tr>'}</tbody></table></div></section><details><summary>How this comparison works</summary><p class="note">Ranges are 95% intervals of B minus A over tasks. Better or worse means the whole range is on one side of zero; a range that touches zero is too close to call. Fewer than five tasks in common shows the rows but no verdict. One-attempt rates use Wilson-based intervals; repeated attempts use a fixed-seed task bootstrap. Speed leaves out tasks either model failed and marks fewer than five tasks both passed as too few.</p></details>"""
    return shell(index, "compare", "Localgauge compare", body, json_url=f"/compare.json?{query}" if query else "/compare.json")


def render_suites_index(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    rows = []
    for row in data.get("rows", []):
        record = index.suites.get(str(row.get("run_id"))) or {}
        setup = record.get("setup") or {}
        title = model_title(setup) if setup else str(row.get("label") or "")
        machine = str(row.get("machine_label") or "")
        details = [part for part in [context_label(setup.get("context")) or "", *label_details(row.get("label"))] if part and part != machine]
        detail_line = " · ".join([*details, machine, str((row.get("task_set") or {}).get("id") or "")])
        rows.append(f'''<article class="panel index-row"><div><h2><a href="/suites/{path_segment(row.get('run_id'))}">{esc(title)}</a></h2><p>{esc(detail_line)}</p></div><p class="index-meta">{pct(row.get('rate'))} · {int(row.get('passes') or 0)}/{int(row.get('attempts') or 0)}</p><p class="index-meta">{esc(str(row.get('finished_at') or row.get('run_id') or '')[:10])}</p></article>''')
    body = f'<header><p class="label">Suites</p><h1 class="h1">Benchmark runs</h1><p class="sub">Newest first. Open one to see each task and attempt.</p></header><section class="index-list">{"".join(rows) or "<p>No benchmark runs yet.</p>"}</section>'
    return shell(index, "suite", "Localgauge suites", body, json_url="/suites.json")


def render_machines_index(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    rows = []
    for row in data.get("rows", []):
        machine = row.get("record") or {}
        rows.append(f'''<article class="panel index-row"><div><h2><a href="/machines/{path_segment(row.get('machine_id'))}">{esc(machine.get('name') or row.get('machine_id'))}</a></h2><p>{esc(machine.get('gpu') or "GPU not reported")}</p></div><p class="index-meta"{evidence_title("measured") if machine.get("evidence") == "measured" else ""}>{esc(f"{machine.get('vram_mib') / 1024:.0f} GiB VRAM" if isinstance(machine.get("vram_mib"), int) else "VRAM not reported")}</p><p class="index-meta">{plural(int(row.get('record_count') or 0), 'result')}</p></article>''')
    body = f'<header><p class="label">Machines</p><h1 class="h1">Machines</h1><p class="sub">Where each result ran. Results from different machines aren\'t compared with each other.</p></header><section class="index-list">{"".join(rows) or "<p>No machines recorded.</p>"}</section>'
    return shell(index, "machine", "Localgauge machines", body, json_url="/machines.json")


def render_machine(index: ViewerIndex, data: Mapping[str, Any], query: str) -> str:
    machine = data["record"]
    facts = [
        ("GPU", machine.get("gpu")),
        ("VRAM", f"{machine.get('vram_mib') / 1024:.1f} GiB" if isinstance(machine.get("vram_mib"), int) else "not reported"),
        ("CPU", machine.get("cpu")),
        ("RAM", f"{machine.get('ram_mib') / 1024:.1f} GiB" if isinstance(machine.get("ram_mib"), int) else "not reported"),
        ("Operating system", machine.get("os")),
        ("Driver", machine.get("driver")),
        ("CUDA", machine.get("cuda")),
        ("llama.cpp build", machine.get("llama_cpp_build")),
    ]
    fact_html = "".join(f"<dt>{esc(label)}</dt><dd class=\"mono\">{esc(value or 'not reported')}</dd>" for label, value in facts)
    unknown = machine.get("unknown_reasons") or {}
    unknown_html = "".join(f"<li><span class=\"mono\">{esc(key)}</span>: {esc(reason)}</li>" for key, reason in unknown.items())
    unknown_section = f'<section class="panel pad"><h2 class="h2">Not reported</h2><ul>{unknown_html}</ul></section>' if unknown_html else ""
    record_count = sum(1 for record in index.records if record.get("machine_id") == data["machine_id"])
    body = f"""<header><h1 class="h1">Localgauge machine: {esc(machine.get('name') or data['machine_id'])}</h1><p class="sub">{esc("Measured on this machine." if machine.get("evidence") == "measured" else f"Evidence: {machine.get('evidence') or 'not reported'}.")}</p></header><section class="grid"><div class="panel pad"><h2 class="h2">Hardware</h2><dl class="mono">{fact_html}</dl></div><div class="panel pad"><h2 class="h2">Results</h2><p><b class="mono">{record_count}</b> {"result" if record_count == 1 else "results"} ran here.</p></div></section>{unknown_section}<details><summary>Raw record (JSON)</summary><pre class="mono">{json_pretty(machine)}</pre></details>"""
    return shell(index, "machine", "Localgauge machine", body, json_url=f"/machines/{path_segment(data['machine_id'])}.json")
