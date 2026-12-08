"""The app's shell: your sets listed on the left, the open set in the middle, and a tray
that appears in the corner while a set is being read.

The look borrows from estimating: a graphite drafting table, sheets drawn on white, and a
highlighter yellow for what to act on (estimators mark what they've counted on the prints).
Walls, doors, windows and rooms keep the overlay colours (red, blue, green, yellow).

  page(title, main_html, active=doc_hash, scripts="")  -> a whole HTML page
  head(title, extra_css="")                            -> <!doctype ...> to </head>
"""
import html

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link href="https://fonts.googleapis.com/css2?family=Instrument+Sans:wdth,wght@75..100,400..700&display=swap" '
         'rel="stylesheet">')

CSS = r"""
<style>
:root {
  --app: #121416; --sheet: #1a1d20; --card: #212529; --hover: #2a2f34; --vellum: #2a2f34;
  --ink: #eceef0; --pencil: #a1a9b1; --quiet: #6f7882; --rule: #30363c; --faint: #1e2124;
  --accent: #ffd43b; --accent-ink: #1a1600; --accent-wash: rgba(255, 212, 59, .12);
  --accepted: #5fd3a0; --accepted-wash: rgba(95, 211, 160, .12);
  --redline: #ff8a7a; --redline-wash: rgba(255, 138, 122, .12); --focus: #ffd43b;
  --text: "Instrument Sans", "Helvetica Neue", "Segoe UI", system-ui, -apple-system, sans-serif; --wide: var(--text);
  --r: 10px; color-scheme: dark;
}
:root[data-theme="light"] {
  --app: #e9ebed; --sheet: #f6f7f8; --card: #fff; --hover: #eef0f2; --vellum: #eef0f2;
  --ink: #1b1f23; --pencil: #59626b; --quiet: #8a929a; --rule: #dde1e5; --faint: #f1f3f5;
  --accent: #ffd43b; --accent-ink: #1a1600; --accent-wash: rgba(240, 190, 0, .16);
  --accepted: #1d7a52; --accepted-wash: rgba(29, 122, 82, .1);
  --redline: #c13a2c; --redline-wash: rgba(193, 58, 44, .08); --focus: #1b1f23; color-scheme: light;
}
* { box-sizing: border-box; }
html, body { height: 100%; }
body { margin: 0; background: var(--app); color: var(--ink); font: 400 15px/1.5 var(--text); -webkit-font-smoothing: antialiased; }
a { color: inherit; }
:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; border-radius: 4px; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
h1, h2, h3 { margin: 0; letter-spacing: -0.01em; }
h2 { font-size: 1.25rem; font-weight: 650; margin-bottom: 14px; }
h3 { font-size: 1rem; font-weight: 650; margin: 26px 0 10px; }
button, .btn, .choose {
  font: 600 .875rem/1 var(--text); padding: 10px 16px; cursor: pointer; text-decoration: none; border-radius: 8px;
  border: 1px solid var(--rule); background: var(--card); color: var(--ink); display: inline-flex; align-items: center;
  gap: 8px; transition: background .12s, border-color .12s; white-space: nowrap;
}
.btn:hover, .choose:hover, button:not(:disabled):hover { background: var(--hover); border-color: var(--quiet); }
button.primary, .btn.primary { background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }
button.primary:not(:disabled):hover, .btn.primary:hover { background: #ffe066; border-color: #ffe066; }
.btn svg, button svg { width: 16px; height: 16px; flex: none; }
button:disabled { opacity: .45; cursor: not-allowed; }
.choose:focus-within { outline: 2px solid var(--focus); outline-offset: 2px; }
input[type=file] { position: absolute; opacity: 0; width: 1px; height: 1px; }
input[type=text], input[type=password], select {
  font: inherit; color: var(--ink); background: var(--vellum); border: 1px solid var(--rule); border-radius: 8px; padding: 8px 11px;
}
input[type=text]:hover, select:hover { border-color: var(--quiet); }
@media (prefers-reduced-motion: reduce) { * { transition: none !important; animation: none !important; scroll-behavior: auto !important; } }

/* ---------------------------------------------------------------- the shell */
.app { display: grid; grid-template-columns: 272px minmax(0, 1fr); height: 100vh; }
.side { display: flex; flex-direction: column; min-height: 0; border-right: 1px solid var(--rule); background: var(--sheet); }
.brand { display: flex; align-items: center; gap: 10px; padding: 18px 18px 14px; font-weight: 700; font-size: 1rem; text-decoration: none; }
.brand svg { width: 26px; height: 26px; flex: none; }
.side .new { margin: 0 14px 12px; justify-content: center; }
.navlink { display: flex; align-items: center; gap: 12px; margin: 0 8px; padding: 8px 10px; border-radius: 8px;
  text-decoration: none; color: var(--pencil); font-weight: 600; }
.navlink svg { width: 18px; height: 18px; flex: none; }
.navlink:hover { background: var(--hover); color: var(--ink); }
.navlink[aria-current="page"] { color: var(--ink); background: var(--hover); }
.libhead { padding: 20px 18px 8px; }
.libhead h2 { font-size: .75rem; font-weight: 650; color: var(--pencil); margin: 0; letter-spacing: .02em; }
.filter { display: flex; align-items: center; gap: 8px; margin: 0 14px 8px; padding: 0 10px; border-radius: 8px;
  background: var(--vellum); border: 1px solid var(--rule); }
.filter svg { width: 15px; height: 15px; color: var(--quiet); flex: none; }
.filter input { background: transparent; border: 0; padding: 7px 0; width: 100%; font-size: .875rem; }
.filter input:focus { outline: none; }
.filter:focus-within { border-color: var(--focus); }
#library { list-style: none; margin: 0; padding: 0 8px 12px; overflow-y: auto; min-height: 0; flex: 1; }
#library a { display: grid; grid-template-columns: 52px minmax(0, 1fr); gap: 10px; align-items: center; padding: 7px 8px;
  border-radius: 8px; text-decoration: none; position: relative; }
#library a:hover { background: var(--hover); }
#library a[aria-current="page"] { background: var(--hover); }
#library a[aria-current="page"]::before { content: ""; position: absolute; left: -8px; top: 10px; bottom: 10px; width: 3px;
  border-radius: 0 3px 3px 0; background: var(--accent); }
#library b { display: block; font-weight: 600; font-size: .875rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#library small { display: flex; align-items: center; gap: 6px; color: var(--pencil); font-size: .75rem; white-space: nowrap; overflow: hidden; }
#library .empty { padding: 10px; font-size: .875rem; }
.sheetthumb { width: 52px; height: 36px; border-radius: 3px; object-fit: cover; object-position: center; background: #fff;
  display: block; box-shadow: 0 0 0 1px var(--rule); }
.dot { width: 7px; height: 7px; border-radius: 50%; background: var(--quiet); flex: none; }
.dot.good { background: var(--accepted); } .dot.check { background: var(--redline); }
.sidefoot { border-top: 1px solid var(--rule); padding: 10px 14px; display: flex; justify-content: flex-end; align-items: center; gap: 8px; }
.sidefoot button { padding: 6px 10px; font-size: .75rem; }
.main { overflow-y: auto; min-height: 0; position: relative; scroll-padding-top: 64px; scroll-behavior: smooth; }
.wrap { max-width: 1180px; margin: 0 auto; padding: 0 36px 120px; }

/* reading tray: only there while something is being read */
.tray { position: fixed; right: 24px; bottom: 20px; width: min(420px, calc(100vw - 48px)); z-index: 30; background: var(--card);
  border: 1px solid var(--rule); border-radius: 12px; box-shadow: 0 16px 40px rgba(0, 0, 0, .35); padding: 14px 16px;
  transform: translateY(calc(100% + 40px)); transition: transform .3s ease; }
.tray.show { transform: none; }
.tray .top { display: flex; align-items: center; gap: 10px; }
.tray strong { flex: 1; min-width: 0; font-size: .875rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tray .pct { font-size: .8125rem; color: var(--pencil); font-variant-numeric: tabular-nums; }
.tray .stage { font-size: .8125rem; color: var(--pencil); margin: 6px 0 10px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tray .stage a { color: var(--ink); font-weight: 600; }
.tray .close { border: 0; background: transparent; padding: 4px; color: var(--pencil); }
.tray .close:hover { background: var(--hover); }
.track { height: 6px; border-radius: 3px; background: var(--vellum); overflow: hidden; }
.track span { display: block; height: 100%; width: 0; background: var(--accent); border-radius: 3px; transition: width .6s ease; }
.tray.failed .track span { background: var(--redline); }
.tray.done .track span { background: var(--accepted); }
.spin { width: 14px; height: 14px; border-radius: 50%; border: 2px solid var(--vellum); border-top-color: var(--accent);
  animation: spin .9s linear infinite; flex: none; }
.tray.done .spin, .tray.failed .spin { display: none; }
@keyframes spin { to { transform: rotate(360deg); } }

/* ---------------------------------------------------------------- home */
.pagehead { padding: 36px 0 22px; }
.pagehead h1 { font-size: 1.75rem; font-weight: 650; }
.pagehead p { color: var(--pencil); margin: 6px 0 0; max-width: 64ch; }
.upload { display: grid; grid-template-columns: minmax(0, 1fr) 300px; border-radius: 14px; background: var(--card);
  border: 1.5px dashed var(--rule); overflow: hidden; transition: border-color .15s, background .15s; }
.upload.drag { border-color: var(--accent); background: var(--accent-wash); }
.upload .field { padding: 30px 32px; display: grid; gap: 12px; align-content: center; grid-template-columns: 56px 1fr; column-gap: 20px; }
.upload .field > svg { width: 56px; height: 56px; color: var(--accent); grid-row: span 3; align-self: start; }
.upload .prompt { font-size: 1.25rem; font-weight: 650; margin: 0; }
.upload .sub { color: var(--pencil); margin: 0; max-width: 52ch; font-size: .9375rem; }
.buttons { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 4px; }
.upload .fields { padding: 22px 24px; display: grid; gap: 12px; align-content: start; border-left: 1px solid var(--rule); }
.upload .fields label { display: grid; gap: 5px; font-size: .8125rem; color: var(--pencil); font-weight: 600; }
.upload .chosen b { display: block; font-size: .9375rem; }
.upload #names { color: var(--pencil); font-size: .8125rem; overflow-wrap: anywhere; }
.results { list-style: none; padding: 0; margin: 14px 0 0; display: grid; gap: 8px; }
.results:empty { display: none; }
.results li { background: var(--card); border: 1px solid var(--rule); border-left: 4px solid var(--quiet); border-radius: var(--r); padding: 12px 16px; }
.results li.ok { border-left-color: var(--accepted); }
.results li.bad { border-left-color: var(--redline); }
.results li.running { border-left-color: var(--accent); }
.results strong { display: block; font-weight: 650; }
.results .msg { color: var(--pencil); font-size: .9rem; }
.results li.bad .msg { color: var(--redline); }
.results a { display: inline-block; margin-top: 6px; font-weight: 650; }
.bar { height: 6px; margin-top: 10px; background: var(--vellum); border-radius: 3px; overflow: hidden; }
.bar span { display: block; height: 100%; width: 0; background: var(--accent); transition: width .5s ease; }
.unlock { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.sets { margin-top: 40px; }
.setgrid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 16px; }
.setcard { display: block; background: var(--card); border: 1px solid var(--rule); border-radius: 12px; overflow: hidden;
  text-decoration: none; transition: border-color .15s, transform .15s; }
.setcard:hover { border-color: var(--quiet); transform: translateY(-2px); }
.setcard img { display: block; width: 100%; aspect-ratio: 3 / 2; object-fit: cover; background: #fff; border-bottom: 1px solid var(--rule); }
.setcard .body { padding: 12px 14px 14px; }
.setcard b { display: block; font-weight: 650; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.setcard .facts { display: flex; gap: 6px 12px; flex-wrap: wrap; margin-top: 4px; font-size: .8125rem; color: var(--pencil); }
.setcard .facts .check { color: var(--redline); font-weight: 600; }
.setcard .facts .good { color: var(--accepted); font-weight: 600; }

/* ---------------------------------------------------------------- a set */
.sethead { display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: 28px; align-items: center; padding: 32px 0 24px; }
.sethead .cover { width: 240px; aspect-ratio: 3 / 2; border-radius: 8px; object-fit: cover; background: #fff;
  box-shadow: 0 0 0 1px var(--rule), 0 10px 30px rgba(0, 0, 0, .25); }
.sethead .info { min-width: 0; }
.sethead h1 { font-size: clamp(1.6rem, 3vw, 2.2rem); font-weight: 650; line-height: 1.15; overflow-wrap: anywhere; }
.meta { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; margin: 8px 0 16px; font-size: .875rem; color: var(--pencil); }
.meta b { color: var(--ink); font-weight: 600; }
.actions { display: flex; gap: 10px; flex-wrap: wrap; }
.status { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px 3px 8px; border-radius: 999px; font-weight: 600;
  font-size: .8125rem; color: var(--pencil); background: var(--vellum); }
.status::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.status.s-standardized, .status.s-accepted, .status.s-warned { color: var(--accepted); background: var(--accepted-wash); }
.status.s-needs_review, .status.s-standardize_failed, .status.s-no_floor_plans { color: var(--redline); background: var(--redline-wash); }
.tally { display: grid; grid-template-columns: repeat(5, 1fr); margin: 0 0 8px; background: var(--card); border: 1px solid var(--rule);
  border-radius: 12px; overflow: hidden; }
.tally div { padding: 14px 18px; }
.tally div + div { border-left: 1px solid var(--rule); }
.tally dt { font-size: .75rem; color: var(--pencil); font-weight: 600; display: flex; align-items: center; gap: 6px; }
.tally dt::before { content: ""; width: 10px; height: 3px; border-radius: 2px; background: var(--quiet); }
.tally .walls dt::before { background: #e0453a; } .tally .doors dt::before { background: #3f84f5; }
.tally .windows dt::before { background: #2fae6a; } .tally .rooms dt::before { background: #f2c230; height: 8px; }
.tally dd { margin: 2px 0 0; font-weight: 650; font-size: 1.5rem; font-variant-numeric: tabular-nums; }
.banner { margin: 16px 0 0; padding: 11px 14px; border-radius: 8px; background: var(--accepted-wash); }
.banner.bad { background: var(--redline-wash); color: var(--redline); }
nav.sections { position: sticky; top: 0; z-index: 5; display: flex; gap: 4px; margin: 20px -36px 0; padding: 0 36px;
  background: color-mix(in srgb, var(--app) 88%, transparent); backdrop-filter: blur(8px); border-bottom: 1px solid var(--rule); overflow-x: auto; }
nav.sections a { padding: 14px 12px 12px; text-decoration: none; font-weight: 600; font-size: .9rem; color: var(--pencil);
  border-bottom: 2px solid transparent; margin-bottom: -1px; white-space: nowrap; }
nav.sections a:hover { color: var(--ink); }
nav.sections a.on { color: var(--ink); border-bottom-color: var(--accent); }
.count { display: inline-block; min-width: 20px; padding: 0 6px; margin-left: 4px; font-size: .75rem; line-height: 18px;
  text-align: center; background: var(--redline); color: #1a0500; font-weight: 700; border-radius: 999px; }
.count.quiet { background: var(--vellum); color: var(--pencil); }
section.part { padding-top: 34px; }
.lead { color: var(--pencil); margin: -6px 0 16px; max-width: 72ch; }
.empty { color: var(--pencil); }

/* floors listed as a table, then each drawn */
.tracks { margin: 0 0 24px; background: var(--card); border: 1px solid var(--rule); border-radius: 12px; overflow: hidden; }
.tr { display: grid; grid-template-columns: 36px minmax(200px, 2fr) minmax(110px, 1fr) repeat(4, 70px) 110px; gap: 12px;
  align-items: center; padding: 10px 16px; }
.tr + .tr { border-top: 1px solid var(--rule); }
.tr.head { color: var(--pencil); font-size: .75rem; font-weight: 600; padding-top: 9px; padding-bottom: 9px; background: var(--faint); }
.tr:not(.head):hover { background: var(--hover); }
.tr .n { color: var(--quiet); text-align: center; font-variant-numeric: tabular-nums; }
.tr .ttl { display: grid; grid-template-columns: 54px minmax(0, 1fr); gap: 12px; align-items: center; min-width: 0; }
.tr .ttl img { width: 54px; height: 36px; border-radius: 3px; object-fit: cover; background: #fff; box-shadow: 0 0 0 1px var(--rule); }
.tr .ttl a { font-weight: 650; text-decoration: none; display: block; }
.tr .ttl a:hover { text-decoration: underline; }
.tr .ttl small { display: block; color: var(--pencil); font-size: .8125rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tr .ttl small .mine { color: var(--accepted); font-weight: 600; }
.tr .sc { color: var(--pencil); font-size: .875rem; }
.tr.head .sc { font-size: inherit; }
.tr .go { justify-self: end; font-size: .8125rem; padding: 7px 12px; }
.floor { display: grid; grid-template-columns: minmax(0, 1fr) 290px; background: var(--card); border: 1px solid var(--rule);
  border-radius: 12px; margin: 0 0 20px; overflow: hidden; }
.drawing { margin: 0; padding: 14px; background: #fff; color-scheme: light; }
.drawing img { display: block; width: 100%; height: auto; }
.drawing.missing { display: grid; place-items: center; color: var(--pencil); min-height: 200px; background: var(--faint); }
.legend { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-top: 10px; font-size: .8125rem; color: #4a4f55; }
.legend .k::before { content: ""; display: inline-block; width: 14px; height: 4px; margin-right: 6px; vertical-align: middle; border-radius: 2px; }
.legend .wall::before { background: #dc0000; }
.legend .door::before { background: #005aff; height: 6px; }
.legend .window::before { background: #00a03c; height: 6px; }
.legend .room::before { background: #ffc800; height: 10px; opacity: .55; }
.legend .unnamed::before { background: #969696; height: 10px; opacity: .4; }
.floor .titleblock { display: flex; flex-direction: column; padding: 20px; border-left: 1px solid var(--rule); }
.floor .level { font-size: 1.35rem; font-weight: 650; margin: 0 0 14px; }
.floor dl { margin: 0; display: grid; gap: 11px; }
.floor dt { font-size: .75rem; color: var(--pencil); font-weight: 600; }
.floor dd { margin: 0; font-weight: 600; }
.floor dd small { display: block; font-weight: 400; color: var(--pencil); font-size: .8125rem; }
.floor .counts { grid-template-columns: 1fr 1fr; margin-top: 18px; padding-top: 16px; border-top: 1px solid var(--rule); }
.floor .counts dd { font-size: 1.25rem; font-variant-numeric: tabular-nums; }
.floor .edit { margin-top: 18px; align-self: stretch; justify-content: center; }
.floor .corrected { margin: 16px 0 0; font-size: .8125rem; color: var(--accepted); font-weight: 600; }
.floor.same { display: block; padding: 18px 20px; }
.floor.same .level { margin: 0 0 4px; font-size: 1.1rem; }
.floor .rooms { grid-column: 1 / -1; border-top: 1px solid var(--rule); }
details > summary { cursor: pointer; font-weight: 650; padding: 13px 20px; list-style-position: inside; }
details > summary:hover { background: var(--hover); }
.floor .rooms .table-wrap, .floor .rooms .fine { padding: 0 20px; }
.fine { color: var(--pencil); font-size: .8125rem; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .9rem; }
th, td { text-align: left; padding: 9px 14px 9px 0; border-bottom: 1px solid var(--rule); white-space: nowrap; }
td.wrap { white-space: normal; }
th { color: var(--pencil); font-weight: 600; font-size: .75rem; }
th:last-child, td:last-child { padding-right: 0; }
tr.low td { color: var(--redline); }

/* review */
.rv { margin: 0 0 24px; }
.rv h3 { margin: 0 0 6px; }
.rv .lead { margin: 0 0 12px; }
.redlines { list-style: none; counter-reset: r; padding: 0; margin: 0; background: var(--card); border: 1px solid var(--rule); border-radius: 12px; overflow: hidden; }
.redlines li { counter-increment: r; display: grid; grid-template-columns: 44px 1fr; padding: 11px 16px 11px 0; }
.redlines li + li { border-top: 1px solid var(--rule); }
.redlines li::before { content: counter(r); color: var(--redline); font-weight: 700; text-align: center; font-variant-numeric: tabular-nums; }
.pages-missed li { grid-template-columns: 44px minmax(140px, auto) 1fr; column-gap: 16px; }
.pages-missed a { font-weight: 650; }
.pages-missed span { color: var(--pencil); }
.ri-floor + .ri-floor { margin-top: 18px; }
.ri-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 0 0 8px; flex-wrap: wrap; }
.ri-head h4 { margin: 0; font-size: .9375rem; font-weight: 650; }
.review-items li { grid-template-columns: 44px minmax(0, 1fr) auto; align-items: center; column-gap: 0; row-gap: 2px; }
.review-items li::before { grid-row: span 2; }
.review-items .ri-what { font-weight: 650; grid-column: 2; }
.review-items .ri-why { color: var(--pencil); font-size: .875rem; grid-column: 2; }
.review-items .ri-show { grid-column: 3; grid-row: 1 / span 2; padding: 7px 14px; font-size: .8125rem; margin-left: 12px; }
.ri-more { margin: 8px 0 0; color: var(--pencil); font-size: .875rem; }
.redbox { background: var(--card); border: 1px solid var(--rule); border-radius: 12px; padding: 0 18px; }
.redbox td:first-child { font-weight: 650; }
.clear { padding: 14px 16px; border-radius: 12px; background: var(--accepted-wash); color: var(--accepted); font-weight: 650; }
.notes { margin-top: 18px; background: var(--card); border: 1px solid var(--rule); border-radius: 12px; }
.notes ul { margin: 0; padding: 6px 24px 16px 40px; color: var(--pencil); font-size: .9rem; }
.notes li { margin: 4px 0; }

/* pages: the set laid out as sheets */
.thumbs { display: grid; grid-template-columns: repeat(auto-fill, minmax(176px, 1fr)); gap: 14px; }
.thumb { margin: 0; background: var(--card); border: 1px solid var(--rule); border-radius: 10px; padding: 10px; display: flex;
  flex-direction: column; position: relative; transition: border-color .15s; }
.thumb:hover { border-color: var(--quiet); }
.thumb.plan, .thumb:has(input[type=checkbox]:checked) { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
.thumb img { display: block; width: 100%; height: auto; background: #fff; border-radius: 4px; }
.thumb:target { outline: 2px solid var(--redline); outline-offset: 2px; }
.thumb figcaption { display: grid; grid-template-columns: 1fr auto; gap: 0 6px; margin-top: 10px; font-size: .8125rem; line-height: 1.4; }
.thumb .sheetno { font-weight: 650; font-size: .9375rem; }
.thumb .pg { color: var(--quiet); text-align: right; }
.thumb .type { grid-column: 1 / -1; color: var(--pencil); }
.thumb .check { display: flex; gap: 8px; align-items: center; margin-top: auto; padding-top: 10px; font-size: .875rem; font-weight: 600; cursor: pointer; }
.thumb .check input { accent-color: var(--accent); width: 16px; height: 16px; }
.thumb .plan-fields { display: none; margin-top: 6px; }
.thumb:has(input[type=checkbox]:checked) .plan-fields { display: block; }
.thumb .plan-fields label { display: block; font-size: .75rem; color: var(--pencil); margin-top: 6px; }
.thumb .plan-fields input { width: 100%; font-size: .8125rem; padding: 6px 8px; margin-top: 2px; }
.thumb .hint { display: block; font-size: .75rem; color: var(--pencil); margin-top: 2px; }
.savebar { position: sticky; bottom: 16px; display: flex; justify-content: space-between; align-items: center; gap: 18px;
  flex-wrap: wrap; margin-top: 18px; padding: 12px 16px; background: var(--card); border: 1px solid var(--rule); border-radius: 12px;
  box-shadow: 0 10px 30px rgba(0, 0, 0, .3); }
.savebar p { margin: 0; color: var(--pencil); max-width: 60ch; font-size: .9rem; }
.pagetable { margin-top: 18px; background: var(--card); border: 1px solid var(--rule); border-radius: 12px; }
.pagetable .table-wrap { padding: 0 20px 10px; }

/* cost */
.warn { margin: 0 0 12px; padding: 10px 14px; border-radius: 8px; background: var(--redline-wash); color: var(--ink); }
.totals { display: grid; grid-template-columns: 1.4fr 1fr; gap: 14px; margin: 0 0 8px; }
.totals > div { padding: 20px 22px; background: var(--card); border: 1px solid var(--rule); border-radius: 12px; }
.totals .big { border-color: color-mix(in srgb, var(--accent) 45%, var(--rule)); background: linear-gradient(160deg, var(--accent-wash), var(--card) 70%); }
.totals span { display: block; font-size: .8125rem; color: var(--pencil); font-weight: 600; }
.totals strong { display: block; font-size: 1.7rem; font-weight: 650; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; margin: 4px 0; }
.totals .big strong { font-size: clamp(1.9rem, 3.6vw, 2.6rem); }
.totals small { color: var(--pencil); font-size: .875rem; }
.cost-grid { display: grid; grid-template-columns: 1fr 1.2fr; gap: 32px; }
.cost-grid > div { min-width: 0; }
table.money td:first-child { white-space: normal; }
table.money tr.sub td { color: var(--pencil); }
table.money tr.total td { font-weight: 700; border-top: 1px solid var(--ink); border-bottom: 0; }
.unconf { color: var(--redline); font-weight: 700; }
#cost details { margin-top: 14px; background: var(--card); border: 1px solid var(--rule); border-radius: 12px; }
#cost details .table-wrap, #cost details .fine { padding: 0 20px; }
#cost details ul { margin: 0; padding: 6px 24px 16px 40px; color: var(--pencil); font-size: .9rem; }
.estimate-form { display: flex; gap: 14px; align-items: end; flex-wrap: wrap; margin-top: 20px; padding: 16px 18px;
  background: var(--card); border: 1px solid var(--rule); border-radius: 12px; }
.estimate-form label { display: flex; flex-direction: column; gap: 5px; font-size: .8125rem; color: var(--pencil); font-weight: 600; }
.estimate-form input, .estimate-form select { font-size: .9375rem; min-width: 200px; }
.estimate-form input { min-width: 240px; }

/* deleting: a red button and a dialog that asks for the password */
.btn.danger, button.danger { color: var(--redline); }
.btn.danger:hover, button.danger:not(:disabled):hover { border-color: var(--redline); background: var(--redline-wash); }
button.danger.solid { background: #e5484d; border-color: #e5484d; color: #fff; }
button.danger.solid:not(:disabled):hover { background: #f2555a; border-color: #f2555a; }
dialog.confirm { width: min(440px, calc(100vw - 32px)); padding: 24px; border: 1px solid var(--rule); border-radius: 14px;
  background: var(--card); color: var(--ink); box-shadow: 0 24px 60px rgba(0, 0, 0, .5); }
dialog.confirm::backdrop { background: rgba(0, 0, 0, .55); backdrop-filter: blur(2px); }
dialog.confirm h2 { font-size: 1.15rem; margin: 0 0 8px; overflow-wrap: anywhere; }
dialog.confirm p { margin: 0 0 14px; color: var(--pencil); font-size: .9375rem; }
dialog.confirm label { display: grid; gap: 6px; font-size: .8125rem; font-weight: 600; color: var(--pencil); margin-bottom: 12px; }
dialog.confirm input { width: 100%; }
dialog.confirm .err { color: var(--redline); min-height: 1.2em; margin: 0 0 10px; font-weight: 600; }
dialog.confirm .buttons { justify-content: flex-end; }
.pagehead + .banner, .banner#home-msg { margin-top: 24px; }

/* ---------------------------------------------------------------- feeling of speed */
/* a thin bar along the top while the next page loads */
.navbar { position: fixed; top: 0; left: 0; right: 0; height: 3px; z-index: 50; pointer-events: none; }
.navbar span { display: block; height: 100%; width: 0; background: var(--accent); box-shadow: 0 0 8px var(--accent);
  opacity: 0; transition: width 8s cubic-bezier(.1, .7, .2, 1), opacity .3s; }
.navbar.go span { width: 85%; opacity: 1; }
.navbar.done span { width: 100%; opacity: 0; transition: width .2s, opacity .4s .2s; }
/* pictures shimmer until they arrive, then fade in */
@keyframes shimmer { from { background-position: 100% 0; } to { background-position: -100% 0; } }
.skel, .drawing:not(.loaded) a, .thumb img, .setcard img, .sethead .cover, .sheetthumb, .tr .ttl img {
  background: linear-gradient(90deg, var(--vellum) 30%, var(--hover) 50%, var(--vellum) 70%) 0 0 / 200% 100%;
  animation: shimmer 1.4s linear infinite; }
.drawing:not(.loaded) a { display: block; border-radius: 6px; position: relative; }
.drawing:not(.loaded) a::after { content: attr(data-loading); position: absolute; inset: 0; display: grid; place-items: center;
  color: var(--pencil); font-size: .875rem; }
.drawing img { transition: opacity .35s; }
.drawing:not(.loaded) img { opacity: 0; }
.drawing:not(.loaded) { background: var(--card); }
button .spin, .btn .spin { border-color: color-mix(in srgb, currentColor 25%, transparent); border-top-color: currentColor; }

/* Layouts follow the room the page actually has beside the sidebar (half a screen is narrow
   even on a big monitor), not the whole window. */
.main { container-type: inline-size; container-name: main; }
@container main (max-width: 1000px) {
  .tr { grid-template-columns: 30px minmax(160px, 1fr) repeat(4, 56px) 96px; }
  .tr .sc, .tr.head .sc { display: none; }
  .floor { grid-template-columns: 1fr; }
  .floor .titleblock { border-left: 0; border-top: 1px solid var(--rule); }
  .upload { grid-template-columns: 1fr; }
  .upload .fields { border-left: 0; border-top: 1px solid var(--rule); grid-template-columns: 1fr 1fr; }
  .upload .chosen { grid-column: 1 / -1; }
}
@container main (max-width: 760px) {
  .wrap { padding: 0 20px 100px; }
  nav.sections { margin: 20px -20px 0; padding: 0 20px; }
  .sethead { grid-template-columns: 1fr; gap: 18px; padding-top: 24px; }
  .sethead .cover { width: min(240px, 100%); }
  .totals, .cost-grid { grid-template-columns: 1fr; }
  .tally { grid-template-columns: repeat(3, 1fr); }
  .tally div:nth-child(4) { border-left: 0; }
  .tally div:nth-child(n+4) { border-top: 1px solid var(--rule); }
  .tr { grid-template-columns: minmax(120px, 1fr) repeat(2, 52px) auto; }
  .tr .n, .tr > :nth-child(6), .tr > :nth-child(7) { display: none; }
  .upload .field { grid-template-columns: 1fr; padding: 24px; }
  .upload .field > svg { grid-row: auto; width: 44px; height: 44px; }
  .upload .fields { grid-template-columns: 1fr; padding: 20px 24px; }
  .estimate-form input, .estimate-form select { min-width: 0; width: 100%; }
  .estimate-form label { flex: 1 1 200px; }
}
@container main (max-width: 480px) {
  .tally { grid-template-columns: repeat(2, 1fr); }
  .tally div { border-left: 0 !important; }
  .tally div:nth-child(n+3) { border-top: 1px solid var(--rule); }
  .pagehead h1 { font-size: 1.4rem; }
  .thumbs { grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); }
}
/* a narrow window: the sidebar becomes a bar along the top */
@media (max-width: 820px) {
  .app { grid-template-columns: 1fr; grid-template-rows: auto minmax(0, 1fr); }
  .side { border-right: 0; border-bottom: 1px solid var(--rule); flex-direction: row; align-items: center; flex-wrap: wrap; }
  .side .libhead, .side .filter, #library { display: none; }
  .side .new { margin: 0 8px 0 auto; }
  .sidefoot { border: 0; }
}
@media (max-width: 520px) {
  .brand span, .navlink span { display: none; }
}
</style>
"""

THEME_JS = """<script>
try { if (localStorage.getItem("theme") === "light") document.documentElement.dataset.theme = "light"; } catch (e) {}
function toggleTheme() {
  const light = document.documentElement.dataset.theme !== "light";
  if (light) document.documentElement.dataset.theme = "light"; else delete document.documentElement.dataset.theme;
  try { localStorage.setItem("theme", light ? "light" : "dark"); } catch (e) {}
  document.querySelectorAll(".theme").forEach(b => b.textContent = light ? "Dark mode" : "Light mode");
}
document.addEventListener("DOMContentLoaded", () => {
  if (document.documentElement.dataset.theme === "light") document.querySelectorAll(".theme").forEach(b => b.textContent = "Dark mode");
});
</script>"""

ICONS = {
    "logo": '<svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="7" fill="var(--accent)"/>'
            '<path d="M8 23V9h16v14H8zm0-7h8m0-7v14" fill="none" stroke="#1a1600" stroke-width="2.2" stroke-linejoin="round"/></svg>',
    "home": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/></svg>',
    "plus": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
    "search": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>',
    "pencil": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/></svg>',
    "download": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 4v11m-5-5l5 5 5-5M5 20h14"/></svg>',
    "upload": '<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><path d="M12 6h17l9 9v27H12z"/><path d="M29 6v9h9"/><path d="M25 36V22m-6 6l6-6 6 6"/></svg>',
    "trash": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/></svg>',
    "close": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true" width="16" height="16"><path d="M6 6l12 12M18 6L6 18"/></svg>',
}

SHELL = """<body>
<div class="navbar" id="navbar" aria-hidden="true"><span></span></div>
<div class="app">
  <aside class="side">
    <a class="brand" href="/">{logo}<span>Plan Reader</span></a>
    <a class="btn primary new" href="/#upload">{plus}Read a new set</a>
    <a class="navlink" href="/"{home_current}>{home}<span>All sets</span></a>
    <div class="libhead"><h2>Recent sets</h2></div>
    <label class="filter">{search}<input type="text" id="libfilter" placeholder="Find a set" aria-label="Find a set"></label>
    <ul id="library" data-active="{active}"><li class="empty">Loading…</li></ul>
    <div class="sidefoot"><button type="button" class="theme" onclick="toggleTheme()">Light mode</button></div>
  </aside>
  <main class="main" id="main"><div class="wrap">{main}</div></main>
</div>
<div class="tray" id="tray" role="status" aria-live="polite">
  <div class="top"><span class="spin" aria-hidden="true"></span><strong id="tr-title"></strong><span class="pct" id="tr-pct"></span>
    <button type="button" class="close" id="tr-close" aria-label="Hide">{close}</button></div>
  <div class="stage" id="tr-stage"></div>
  <div class="track" role="progressbar" aria-label="Reading progress" aria-valuemin="0" aria-valuemax="100" id="tr-track"><span id="tr-fill"></span></div>
</div>
"""

SHELL_JS = r"""<script>
(() => {
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
const lib = document.getElementById("library"), active = lib.dataset.active;
const dotClass = s => ["standardized", "accepted", "warned"].includes(s) ? "good" : ["needs_review", "standardize_failed", "no_floor_plans"].includes(s) ? "check" : "";
let sets = [];
function drawLibrary() {
  const q = (document.getElementById("libfilter").value || "").toLowerCase();
  const rows = sets.filter(r => !q || [r.original_filename, r.project].join(" ").toLowerCase().includes(q));
  if (!sets.length) { lib.innerHTML = '<li class="empty">No sets yet. Read one and it appears here.</li>'; return; }
  if (!rows.length) { lib.innerHTML = '<li class="empty">No set matches.</li>'; return; }
  lib.innerHTML = rows.map(r => `<li><a href="/view/${r.doc_hash}"${r.doc_hash === active ? ' aria-current="page"' : ""}>
    <img class="sheetthumb" src="/cover/${r.doc_hash}" alt="" loading="lazy"><span><b>${esc(r.original_filename)}</b>
    <small><span class="dot ${dotClass(r.status)}"></span>${esc(r.status_label)}${r.floors ? ` · ${r.floors} floor${r.floors > 1 ? "s" : ""}` : ""}</small></span></a></li>`).join("");
}
window.refreshLibrary = async () => {
  try { sets = await (await fetch("/api/recent")).json(); } catch (e) { return; }
  drawLibrary(); document.dispatchEvent(new CustomEvent("sets", {detail: sets}));
};
document.getElementById("libfilter").addEventListener("input", drawLibrary);
refreshLibrary();

// ---------------------------------------------------------------- reading tray
const $ = id => document.getElementById(id), tray = $("tray");
let following = null, hideTimer = null;
$("tr-close").onclick = () => tray.classList.remove("show");
function show(title, stage, pct, state) {
  $("tr-title").textContent = title; $("tr-stage").innerHTML = stage;
  $("tr-fill").style.width = `${pct || 0}%`; $("tr-track").setAttribute("aria-valuenow", pct || 0);
  $("tr-pct").textContent = state === "busy" ? `${pct || 0}%` : "";
  tray.classList.toggle("done", state === "done"); tray.classList.toggle("failed", state === "failed");
  tray.classList.add("show");
}
window.trayShow = show;
window.playerFollow = (jobId, filename) => { following = {job_id: jobId, filename}; clearTimeout(hideTimer); tick(); };
async function tick() {
  if (!following) {
    try { const list = await (await fetch("/api/jobs")).json(); if (list.length) following = list[0]; } catch (e) {}
    if (!following) return setTimeout(tick, 3000);
  }
  let job;
  try { job = await (await fetch(`/api/jobs/${following.job_id}`)).json(); }
  catch (e) { following = null; return setTimeout(tick, 3000); }
  const name = job.filename || following.filename;
  if (job.status === "running") {
    clearTimeout(hideTimer);
    show(`Reading ${name}`, esc(job.stage) + (job.steps ? ` · ${job.step} of ${job.steps}` : ""), job.percent, "busy");
    return setTimeout(tick, 700);
  }
  const r = job.result || {};
  const failed = job.status === "failed" || r.status === "rejected";
  const here = r.doc_hash && location.pathname === `/view/${r.doc_hash}`;
  show(failed ? `Couldn't read ${name}` : `Read ${name}`,
       failed ? esc(r.message || "Reading failed.") : (r.doc_hash && !here ? `<a href="/view/${r.doc_hash}">Open the results</a>` : "Done."),
       100, failed ? "failed" : "done");
  following = null; refreshLibrary();
  if (here && r.reload) location.href = `/view/${r.doc_hash}?msg=` + encodeURIComponent(r.message || "Read again.");
  hideTimer = setTimeout(() => tray.classList.remove("show"), 8000);
  setTimeout(tick, 1500);
}
tick();

// ---------------------------------------------------------------- feeling of speed
// a bar along the top as soon as a link or form is used, until the next page shows
const navbar = $("navbar");
const going = () => { navbar.classList.remove("done"); void navbar.offsetWidth; navbar.classList.add("go"); };
document.addEventListener("click", ev => {
  const a = ev.target.closest("a[href]");
  if (!a || ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || a.target === "_blank") return;
  const url = new URL(a.href, location.href);
  if (url.origin !== location.origin || url.pathname.startsWith("/download/") || (url.pathname === location.pathname && url.hash)) return;
  going();
});
// buttons say what they're doing while a form is sent
document.addEventListener("submit", ev => {
  const b = ev.target.querySelector("button[type=submit], button.primary");
  if (b) { b.innerHTML = `<span class="spin" aria-hidden="true"></span>${esc(b.dataset.busy || "Working…")}`;
           setTimeout(() => { b.disabled = true; }, 0); }
  going();
});
window.addEventListener("pageshow", () => { navbar.classList.remove("go"); navbar.classList.add("done"); });

// section tabs follow the scroll
const tabs = [...document.querySelectorAll("nav.sections a")];
if (tabs.length) {
  const main = $("main");
  const onScroll = () => {
    let cur = tabs[0];
    for (const a of tabs) { const t = document.querySelector(a.getAttribute("href")); if (t && t.getBoundingClientRect().top < 120) cur = a; }
    tabs.forEach(a => a.classList.toggle("on", a === cur));
  };
  main.addEventListener("scroll", onScroll, {passive: true}); onScroll();
}
})();
</script>"""


def head(title, extra_css=""):
    return (f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<meta name="csrf-token" content="__CSRF_TOKEN__">\n<title>{html.escape(title)}</title>\n'
            f'{THEME_JS}{FONTS}{CSS}{extra_css}</head>\n')


def page(title, main_html, active="", scripts="", home=False):
    shell = SHELL.format(main=main_html, active=html.escape(active), home_current=' aria-current="page"' if home else "",
                         **ICONS)
    return head(title) + shell + SHELL_JS + scripts + "\n</body>\n</html>"
