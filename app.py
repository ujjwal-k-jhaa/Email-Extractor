import re
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from urllib.parse import urljoin, urlparse

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

st.set_page_config(page_title="Email Extractor", page_icon="📧", layout="wide")

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
JUNK = ("sentry", "wixpress", "example.", "domain.com", "yourname", "email.com", "godaddy", "schema.org", "w3.org", "u003e")
EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
HINTS = ("contact", "about", "reach", "get-in-touch", "location")
MAX_BYTES = 1_500_000  # never download more than ~1.5 MB per page


def decode_cf(h):
    try:
        k = int(h[:2], 16)
        return "".join(chr(int(h[i:i + 2], 16) ^ k) for i in range(2, len(h), 2))
    except Exception:
        return ""


def clean(e):
    e = e.strip().strip(".,;:()<>[]\"'").lower()
    if e.endswith(EXT) or any(j in e for j in JUNK):
        return ""
    return e


LEFT_RE = re.compile(r"[A-Za-z0-9._%+\-]{1,64}$")
RIGHT_RE = re.compile(r"[A-Za-z0-9.\-]{1,255}")
LONG_TOKEN = re.compile(r"\S{200,}")  # embedded images / minified blobs: never contain real emails


def emails_in(text):
    """Find emails by looking only around each '@'. Linear time, immune to regex backtracking."""
    text = LONG_TOKEN.sub(" ", text)
    out = []
    for n, m in enumerate(re.finditer("@", text)):
        if n > 500:
            break
        left = LEFT_RE.search(text[max(0, m.start() - 64):m.start()])
        right = RIGHT_RE.match(text[m.end():m.end() + 255])
        if not (left and right):
            continue
        dom = right.group().strip(".-")
        mm = re.match(r"^(?:[A-Za-z0-9\-]+\.)+[A-Za-z]{2,}", dom)
        if mm:
            out.append(left.group() + "@" + mm.group())
    return out


def find(html):
    out = set()
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.select('a[href^="mailto:"]'):
        out.add(clean(a["href"][7:].split("?")[0]))
    for t in soup.select("[data-cfemail]"):
        out.add(clean(decode_cf(t["data-cfemail"])))
    for m in emails_in(soup.get_text(" ")) + emails_in(html):
        out.add(clean(m))
    return {e for e in out if e}, soup


def get(url, timeout, deadline):
    """Fetch one page. Never raises, never hangs past the deadline, never reads huge files."""
    try:
        if time.time() > deadline:
            return None
        r = requests.get(url, headers=HEADERS, timeout=(timeout, timeout), stream=True)
        if not r.ok or "html" not in r.headers.get("Content-Type", "html").lower():
            r.close()
            return None
        chunks, size = [], 0
        raw = r.raw
        reader = (lambda n: raw.read1(n, decode_content=True)) if hasattr(raw, "read1") else (lambda n: raw.read(n, decode_content=True))
        while size <= MAX_BYTES and time.time() < deadline:
            chunk = reader(16384)  # returns as soon as ANY data arrives, so slow servers can't block us
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        r.close()
        return b"".join(chunks).decode(r.encoding or "utf-8", errors="ignore")
    except Exception:
        return None


def normalize(site):
    site = str(site).strip()
    if not site or site.lower() == "nan":
        return ""
    if not site.startswith(("http://", "https://")):
        site = "https://" + site
    return site


def scrape(site, timeout=10, budget=45):
    """Find emails for one website. Always returns within ~budget seconds and never raises."""
    try:
        deadline = time.time() + budget
        p = urlparse(site)
        if not p.netloc:
            return ""
        base = f"{p.scheme}://{p.netloc}/"
        emails, seen, links = set(), set(), []
        for url in [site, base]:
            if url in seen:
                continue
            seen.add(url)
            html = get(url, timeout, deadline)
            if not html:
                continue
            found, soup = find(html)
            emails |= found
            for a in soup.find_all("a", href=True):
                h = urljoin(url, a["href"])
                if urlparse(h).netloc == p.netloc and any(k in h.lower() for k in HINTS):
                    links.append(h.split("#")[0])
        if not emails:
            for url in list(dict.fromkeys(links))[:4] + [base + "contact", base + "contact-us"]:
                if url in seen:
                    continue
                seen.add(url)
                html = get(url, timeout, deadline)
                if html:
                    emails |= find(html)[0]
                if emails:
                    break
        root = ".".join(p.netloc.replace("www.", "").split(".")[-2:])
        own = sorted(e for e in emails if e.split("@")[-1].endswith(root))
        return "; ".join(own or sorted(emails))
    except Exception:
        return ""


def guess_column(columns):
    """Pick the column holding each business's own website (never Booking / Google Maps links)."""
    cols = list(columns)
    low = [str(c).lower().strip() for c in cols]
    for want in ("website", "web site", "website url", "site", "url", "link"):
        if want in low:
            return cols[low.index(want)]
    bad = ("booking", "maps", "google", "reserve", "order", "menu", "image", "photo")
    for c, l in zip(cols, low):
        if any(k in l for k in ("website", "url", "site", "web")) and not any(b in l for b in bad):
            return c
    return cols[0]


st.title("📧 Email Extractor")
st.write("Upload a CSV or Excel file with a column of website links. The app visits each site and adds an **Email** column.")

up = st.file_uploader("Spreadsheet", type=["csv", "xlsx"])
if up:
    df = pd.read_excel(up) if up.name.lower().endswith("xlsx") else pd.read_csv(up)
    df = df.reset_index(drop=True)
    st.caption(f"{len(df)} rows loaded")
    guess = list(df.columns).index(guess_column(df.columns))
    col = st.selectbox("Which column has the website links?", df.columns, index=guess)

    c1, c2, c3 = st.columns(3)
    workers = c1.slider("Parallel visits", 1, 16, 6)
    timeout = c2.slider("Timeout per page (seconds)", 5, 30, 10)
    batch = c3.number_input("Rows per run (smaller = safer)", 10, max(len(df), 10), min(len(df), 50), step=10)

    # Keep results in memory so a second run only continues where the first stopped.
    key = f"{up.name}-{len(df)}-{col}"
    if st.session_state.get("key") != key:
        st.session_state["key"] = key
        st.session_state["emails"] = {}  # row index -> email string ("" = checked, none found)
    done = st.session_state["emails"]

    todo = [i for i in range(len(df)) if i not in done]
    st.write(f"**{len(done)}** rows checked, **{len(todo)}** left.")
    st.warning("Keep this tab open and in front while it runs. If your computer sleeps or the tab disconnects, "
               "just upload the same file and run again — but results already in memory are lost, so download often.")

    def build_output():
        out = df.copy()
        out["Email"] = [done.get(i, "") for i in range(len(df))]
        return out

    if todo and st.button(f"Extract next {min(batch, len(todo))} rows", type="primary"):
        chunk = todo[: int(batch)]
        sites = {i: normalize(df.loc[i, col]) for i in chunk}
        bar, status, live = st.progress(0.0), st.empty(), st.empty()
        cache, n, started = {}, 0, {}
        HARD_LIMIT = 60  # give up on any single site after this many seconds
        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            def work(i):
                started[i] = time.time()
                s = sites[i]
                if not s:
                    return ""
                k = urlparse(s).netloc
                if k not in cache:
                    cache[k] = scrape(s, timeout)
                return cache[k]

            pending = {ex.submit(work, i): i for i in chunk}
            while pending:
                finished, _ = wait(list(pending), timeout=5, return_when=FIRST_COMPLETED)
                for f in finished:
                    i = pending.pop(f)
                    try:
                        done[i] = f.result()
                    except Exception:
                        done[i] = ""
                    n += 1
                now = time.time()
                for f, i in list(pending.items()):
                    if i in started and now - started[i] > HARD_LIMIT:
                        pending.pop(f)
                        done[i] = ""
                        n += 1
                bar.progress(min(n / len(chunk), 1.0))
                status.write(f"{n}/{len(chunk)} in this run")
                live.dataframe(build_output(), use_container_width=True)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        st.rerun()

    if done:
        out = build_output()
        found = int((out["Email"] != "").sum())
        st.success(f"Emails found for {found} of {len(done)} rows checked")
        st.download_button("Download CSV with emails (so far)", out.to_csv(index=False).encode("utf-8"),
                           "with_emails.csv", "text/csv")
        st.dataframe(out, use_container_width=True)
