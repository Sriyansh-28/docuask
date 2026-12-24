"""Rebuild eval/corpus and eval/sources.csv from the original datasets.

    python eval/build_corpus.py <folder with CUAD_v1.zip and doc2dial_v1.0.1.zip>

The result is committed, so scoring never needs this. It is here to show exactly
which documents were picked and how. See eval/SOURCES.md for where to get the
two zip files. The FDA pages are fetched as dated Internet Archive copies.
"""

import csv
import gzip
import hashlib
import json
import random
import re
import sys
import time
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).parent
CORPUS = HERE / "corpus"
SEED = 2026

CUAD_MD5 = "c38f490a984420b8a62600db401fafd5"
CONTRACTS = 20
# Shorter ones have so few passages that five of them are most of the contract.
CONTRACT_CHARS = (15_000, 120_000)
SUPPORT_PAGES = 120


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:70].strip("-")


def contracts(folder: Path):
    """A random 20 of CUAD's 510 contracts, between 15,000 and 120,000 characters."""
    path = folder / "CUAD_v1.zip"
    if hashlib.md5(path.read_bytes()).hexdigest() != CUAD_MD5:
        sys.exit(f"{path} is not the file from Zenodo record 4595826")
    with zipfile.ZipFile(path) as z:
        data = json.loads(z.read("CUAD_v1/CUAD_v1.json"))["data"]
    texts = {c["title"]: c["paragraphs"][0]["context"] for c in data}
    low, high = CONTRACT_CHARS
    fits = sorted(t for t, text in texts.items() if low <= len(text) <= high)
    for title in random.Random(SEED).sample(fits, CONTRACTS):
        # "ABILITYINC_06_15_2020-EX-4.25-SERVICES AGREEMENT" -> "abilityinc services-agreement"
        name = slug(title.split("_")[0]) + "-" + slug(title.split("-")[-1])
        yield name, title, "https://zenodo.org/records/4595826", texts[title]


def support(folder: Path):
    """A random 120 of doc2dial's 488 government service pages."""
    with zipfile.ZipFile(folder / "doc2dial_v1.0.1.zip") as z:
        domains = json.loads(z.read("doc2dial_doc.json"))["doc_data"]
    pages = {doc_id: page for pages in domains.values() for doc_id, page in pages.items()}
    for doc_id in random.Random(SEED).sample(sorted(pages), SUPPORT_PAGES):
        title, number = doc_id.rsplit("#", 1)
        name = slug(title) + "-" + slug(number)
        yield name, doc_id, "https://doc2dial.github.io", pages[doc_id]["doc_text"]


class Article(HTMLParser):
    """The text of an fda.gov page: its <article>, without menus and side columns."""

    BLOCKS = {"p", "li", "h1", "h2", "h3", "h4", "h5", "tr", "div", "br", "ul", "ol", "table"}
    SKIP = {"aside", "nav", "script", "style", "button", "form", "svg"}

    def __init__(self) -> None:
        super().__init__()
        self.inside = False
        self.skipping = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "article" and dict(attrs).get("id") == "main-content":
            self.inside = True
        if tag in self.SKIP:
            self.skipping += 1
        if tag in self.BLOCKS:
            self.parts.append("\n")
        if tag in {"td", "th"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag == "article":
            self.inside = False
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.inside and not self.skipping:
            self.parts.append(re.sub(r"\s+", " ", data))

    def text(self) -> str:
        lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(self.parts).split("\n"))
        return "\n".join(line for line in lines if line)


def devices(folder: Path):
    """The pages listed in eval/fda_pages.txt, chosen by hand to cover many topics."""
    cache = folder / "fda"
    cache.mkdir(exist_ok=True)
    for line in (HERE / "fda_pages.txt").read_text(encoding="utf-8").split("\n"):
        if not line:
            continue
        date, url = line.split()
        saved = cache / (url.rsplit("/", 1)[-1] + ".html")
        if not saved.exists():
            # id_ asks the archive for the page as it was, without its own toolbar.
            request = urllib.request.Request(
                f"https://web.archive.org/web/{date}id_/{url}",
                headers={"User-Agent": "docuask-eval"},
            )
            with urllib.request.urlopen(request, timeout=60) as reply:
                body = reply.read()
            saved.write_bytes(gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body)
            time.sleep(1)
        article = Article()
        article.feed(saved.read_text(encoding="utf-8"))
        title = url.rsplit("/", 1)[-1]
        yield slug(title), title, f"https://web.archive.org/web/{date}/{url}", article.text()


def main() -> None:
    folder = Path(sys.argv[1])
    rows = []
    for domain, documents in (("contracts", contracts), ("devices", devices), ("support", support)):
        target = CORPUS / domain
        target.mkdir(parents=True, exist_ok=True)
        for old in target.glob("*.txt"):
            old.unlink()
        for name, title, source, text in documents(folder):
            path = target / f"{name}.txt"
            if path.exists():
                sys.exit(f"two documents are called {name}")
            path.write_text(text.strip() + "\n", encoding="utf-8", newline="\n")
            rows.append([domain, name, title, source, len(text)])
        print(domain, sum(r[0] == domain for r in rows), sum(r[4] for r in rows if r[0] == domain))
    with open(HERE / "sources.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["domain", "document", "title", "source", "characters"])
        writer.writerows(rows)


if __name__ == "__main__":
    main()
