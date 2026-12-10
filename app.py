import re
from concurrent.futures import ThreadPoolExecutor, as_completed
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


def find(html):
    out = set()
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.select('a[href^="mailto:"]'):
        out.add(clean(a["href"][7:].split("?")[0]))
    for t in soup.select("[data-cfemail]"):
        out.add(clean(decode_cf(t["data-cfemail"])))
    for m in EMAIL_RE.findall(soup.get_text(" ")) + EMAIL_RE.findall(html):
        out.add(clean(m))
    return {e for e in out if e}, soup


def get(url, timeout):
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        if r.ok:
            return r.text
    except requests.RequestException:
        pass
    return None


def normalize(site):
    site = str(site).strip()
    if not site or site.lower() == "nan":
        return ""
    if not site.startswith(("http://", "https://")):
        site = "https://" + site
    return site


def scrape(site, timeout=12):
    p = urlparse(site)
    base = f"{p.scheme}://{p.netloc}/"
    emails, seen, links = set(), set(), []
    for url in [site, base]:
        if url in seen:
            continue
        seen.add(url)
        html = get(url, timeout)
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
            html = get(url, timeout)
            if html:
                emails |= find(html)[0]
            if emails:
                break
    root = ".".join(p.netloc.replace("www.", "").split(".")[-2:])
    own = sorted(e for e in emails if e.split("@")[-1].endswith(root))
    return "; ".join(own or sorted(emails))


st.title("📧 Email Extractor")
st.write("Upload a CSV or Excel file that has a column of website links. The app visits each site and adds an **Email** column.")

up = st.file_uploader("Spreadsheet", type=["csv", "xlsx"])
if up:
    df = pd.read_excel(up) if up.name.lower().endswith("xlsx") else pd.read_csv(up)
    st.caption(f"{len(df)} rows loaded")
    guess = next((i for i, c in enumerate(df.columns) if any(k in c.lower() for k in ("website", "url", "site", "web"))), 0)
    col = st.selectbox("Which column has the website links?", df.columns, index=guess)
    c1, c2 = st.columns(2)
    workers = c1.slider("Parallel visits", 1, 16, 8)
    timeout = c2.slider("Timeout per page (seconds)", 5, 30, 12)

    if st.button("Extract emails", type="primary"):
        sites = [normalize(s) for s in df[col]]
        results, cache = [""] * len(df), {}
        bar, status = st.progress(0.0), st.empty()

        def work(i, s):
            if not s:
                return i, ""
            k = urlparse(s).netloc
            if k not in cache:
                cache[k] = scrape(s, timeout)
            return i, cache[k]

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(work, i, s) for i, s in enumerate(sites)]
            for n, f in enumerate(as_completed(futs), 1):
                i, r = f.result()
                results[i] = r
                bar.progress(n / len(df))
                status.write(f"{n}/{len(df)} done")
        df["Email"] = results
        st.session_state["out"] = df

if "out" in st.session_state:
    out = st.session_state["out"]
    found = int((out["Email"] != "").sum())
    st.success(f"Found emails for {found} of {len(out)} rows")
    st.dataframe(out, use_container_width=True)
    st.download_button("Download CSV with emails", out.to_csv(index=False).encode("utf-8"),
                       "with_emails.csv", "text/csv")
