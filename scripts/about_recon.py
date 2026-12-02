"""Phase 3 recon: open the About tab, click through every sub-section like a person,
and save the GraphQL responses + HTML per section."""
import json, re, sys, time, random
from pathlib import Path
from urllib.parse import parse_qs
from fbscrapper.browser import open_session
from fbscrapper.resolver import ProfileRef, InputKind

url, label = sys.argv[1], sys.argv[2]
out = Path("recon") / label; (out / "graphql").mkdir(parents=True, exist_ok=True)
seq = 0
def on_resp(r):
    global seq
    if "/api/graphql" not in r.url: return
    try: body = r.text()
    except Exception: return
    name = parse_qs(r.request.post_data or "").get("fb_api_req_friendly_name", ["?"])[0]
    seq += 1; (out / "graphql" / f"{seq:04d}_{name}.txt").write_text(body)
    print("  gql", seq, name, len(body))
with open_session() as s:
    s.page.on("response", on_resp)
    s.human.goto(url); s.check()
    (out / "about.html").write_text(s.page.content())
    links = s.page.evaluate("""() => [...document.querySelectorAll('a[href*="directory_"]')]
        .map(a => ({text: a.innerText.trim(), href: a.href})).filter(l => l.text && l.text.length < 60)""")
    seen, sections = set(), []
    for l in links:
        if l["href"] not in seen and re.search(r"directory_", l["href"]): seen.add(l["href"]); sections.append(l)
    print("sections:", json.dumps(sections, ensure_ascii=False, indent=1))
    for sec in sections:
        loc = s.page.locator(f'a[href="{sec["href"]}"]').first
        try:
            s.human.move_mouse(); loc.click(timeout=5000)
        except Exception as e:
            print("click failed", sec["text"], e); continue
        time.sleep(random.uniform(3, 5)); s.check()
        safe = re.sub(r"\W", "_", sec["text"])[:30]
        s.page.screenshot(path=str(out / f"sec_{safe}.png"))
        print("clicked", sec["text"], "->", s.page.url)
