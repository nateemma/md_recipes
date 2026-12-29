#!/usr/bin/env python3
"""Turn a recipe web page into a corpus file in incoming/.

Most recipe sites embed the recipe as schema.org/Recipe JSON-LD for search
engines. That is the same structured data this site publishes, so reading it is
far more reliable than scraping the visible page: title, ingredients, steps,
times and yield arrive as fields, not as layout.

    python tools/fetch_recipe.py URL                       # writes incoming/<Slug>.md
    python tools/fetch_recipe.py URL --category Dinner --cuisine American

It never writes to recipes/. The file lands in incoming/ for you to read and
correct, then `make import` validates it against the corpus and `make import-go`
copies it in (Constitution Principle VI: propose, don't decide).

Conventions follow the corpus's existing web recipes: Authors is the site, the
headnote ends "Adapted from: <url>", and Summary is the title.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# The emitter is otherwise for tests only. Using it here, outside the build path,
# means a fetched recipe is written by the same code the round-trip fixtures prove.
from src.emitter import emit  # noqa: E402
from src.model import ComponentGroup, Recipe  # noqa: E402
from src.vocabulary import Vocabulary  # noqa: E402

INCOMING = ROOT / "incoming"
VOCABULARY = ROOT / "data" / "vocabulary.json"

# Some sites refuse the default Python user agent outright.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)

_JSONLD = re.compile(
    r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.S | re.I
)
_TAG = re.compile(r"<[^>]+>")
_ISO_DURATION = re.compile(
    r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:\d+(?:\.\d+)?S)?)?$", re.I
)


class FetchError(Exception):
    """Something the user has to act on, said plainly."""


# -- finding the recipe -----------------------------------------------------------


def find_recipe_jsonld(page: str) -> dict:
    """The first schema.org Recipe object on the page, wherever it is nested."""
    for block in _JSONLD.findall(page):
        try:
            data = json.loads(block.strip())
        except json.JSONDecodeError:
            continue  # sites ship broken blocks alongside good ones
        found = _search(data)
        if found is not None:
            return found
    raise FetchError(
        "No schema.org Recipe data on that page. The site may not publish it, or the "
        "page may need a login. Copy the recipe into incoming/ by hand from "
        "docs/recipe-template.md instead."
    )


def _search(node) -> dict | None:
    if isinstance(node, list):
        for item in node:
            found = _search(item)
            if found is not None:
                return found
    elif isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "Recipe" in kinds:
            return node
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in node:
                found = _search(node[key])
                if found is not None:
                    return found
    return None


# -- cleaning values ----------------------------------------------------------------


def clean(text) -> str:
    """Entities decoded, tags dropped, whitespace collapsed. Nothing reworded."""
    if text is None:
        return ""
    text = html.unescape(_TAG.sub(" ", str(text)))
    return re.sub(r"\s+", " ", text).strip()


def _first(value):
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _strings(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    if isinstance(value, list):
        return [clean(v) for v in value if clean(v)]
    return [clean(value)]


def slug_for(title: str) -> str:
    """'Big Mac Pot Pie' -> 'BigMacPotPie', the corpus's unprefixed form."""
    words = re.findall(r"[A-Za-z0-9]+", title)
    return "".join(w[0].upper() + w[1:] for w in words)


def total_time(recipe: dict) -> str:
    """ISO 8601 duration -> the corpus's free text. Empty if none is given."""
    minutes = _minutes(recipe.get("totalTime"))
    if minutes is None:
        prep, cook = _minutes(recipe.get("prepTime")), _minutes(recipe.get("cookTime"))
        if prep is None and cook is None:
            return ""
        minutes = (prep or 0) + (cook or 0)
    if minutes <= 0:
        return ""
    if minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{minutes} minutes"


def _minutes(value) -> int | None:
    m = _ISO_DURATION.match(str(_first(value) or "").strip())
    if not m or not any(m.groups()):
        return None
    days, hours, mins = (int(g) if g else 0 for g in m.groups())
    return days * 1440 + hours * 60 + mins


def servings(recipe: dict) -> str:
    value = recipe.get("recipeYield")
    if isinstance(value, list):
        # Often ["6", "6 servings"]; the fuller form reads better.
        texts = [clean(v) for v in value if clean(v)]
        return max(texts, key=len) if texts else ""
    return clean(value)


def site_name(recipe: dict, url: str) -> str:
    """The publisher, as the corpus credits web recipes ('Half Baked Harvest')."""
    publisher = _first(recipe.get("publisher"))
    if isinstance(publisher, dict) and clean(publisher.get("name")):
        return clean(publisher["name"])
    host = urlparse(url).hostname or ""
    host = host.removeprefix("www.")
    return host.split(".")[0].capitalize() if host else ""


def pick(candidates: list[str], allowed: list[str], variants: dict[str, str]) -> str | None:
    """The first candidate in the vocabulary, matched case-insensitively."""
    lookup = {a.lower(): a for a in allowed}
    lookup.update({k.lower(): v for k, v in variants.items()})
    for c in candidates:
        if c.lower() in lookup:
            return lookup[c.lower()]
    return None


# -- the sections ---------------------------------------------------------------------


def ingredients(recipe: dict) -> list[ComponentGroup]:
    lines = [clean(i) for i in recipe.get("recipeIngredient") or recipe.get("ingredients") or []]
    return [ComponentGroup(items=[l for l in lines if l])]


def instructions(recipe: dict) -> list[ComponentGroup]:
    """HowToSteps as one list; HowToSections as labelled groups, like the corpus."""
    raw = recipe.get("recipeInstructions") or []
    if isinstance(raw, str):
        raw = [raw]

    groups: list[ComponentGroup] = []
    loose = ComponentGroup(ordered=True)
    for item in raw:
        if isinstance(item, dict) and "HowToSection" in str(item.get("@type")):
            if loose.items:
                groups.append(loose)
                loose = ComponentGroup(ordered=True)
            name = clean(item.get("name"))
            steps = [_step_text(s) for s in item.get("itemListElement") or []]
            groups.append(
                ComponentGroup(
                    label=name or None,
                    label_raw=f"{name}:" if name else None,
                    items=[s for s in steps if s],
                    ordered=True,
                )
            )
        else:
            text = _step_text(item)
            if text:
                loose.items.append(text)
    if loose.items:
        groups.append(loose)
    return groups


def _step_text(step) -> str:
    if isinstance(step, dict):
        return clean(step.get("text") or step.get("name"))
    return clean(step)


# -- putting it together ----------------------------------------------------------------


def build_recipe(
    data: dict,
    url: str,
    vocab: Vocabulary,
    *,
    category: str | None = None,
    cuisine: str | None = None,
    author: str | None = None,
    now: datetime | None = None,
) -> Recipe:
    title = clean(data.get("name"))
    if not title:
        raise FetchError("The page's recipe data has no name.")

    category = category or pick(
        _strings(data.get("recipeCategory")), vocab.categories, vocab.category_variants
    )
    cuisine = cuisine or pick(
        _strings(data.get("recipeCuisine")), vocab.cuisines, vocab.cuisine_variants
    )
    missing, fill = [], []
    if not category:
        missing.append(
            f"Category: the page says {_strings(data.get('recipeCategory')) or 'nothing'}; "
            f"choose one of: {', '.join(vocab.categories)}"
        )
        fill.append("CATEGORY=...")
    if not cuisine:
        missing.append(
            f"Cuisine: the page says {_strings(data.get('recipeCuisine')) or 'nothing'}; "
            f"choose one of: {', '.join(vocab.cuisines)}"
        )
        fill.append("CUISINE=...")
    if missing:
        # Show the make form: that is how this is normally run. (Running the script
        # directly takes --category / --cuisine instead.)
        raise FetchError(
            "The page doesn't say which category or cuisine fits the site's vocabulary.\n  "
            + "\n  ".join(missing)
            + f"\nRun it again, filling in the choice:\n  make fetch URL='{url}' {' '.join(fill)}"
            + "\n(Put quotes around two-word choices: CUISINE='Middle Eastern'.)"
        )

    description = clean(data.get("description"))
    headnote = f"Adapted from: <{url}>"
    if description:
        headnote = f"{description}\n\n{headnote}"

    tt = total_time(data)
    return Recipe(
        slug=slug_for(title),
        title=title,
        summary=title,
        date=(now or datetime.now()).replace(second=0, microsecond=0),
        category=category,
        cuisine=cuisine,
        tags=[],
        authors=[author or site_name(data, url)],
        total_time_raw=tt or None,
        servings=servings(data) or None,
        headnote=headnote,
        ingredients=ingredients(data),
        instructions=instructions(data),
    )


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, errors="replace")
    except OSError as exc:
        raise FetchError(f"Couldn't fetch {url}: {exc}") from exc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url")
    ap.add_argument("--category", help="override, from the site's category vocabulary")
    ap.add_argument("--cuisine", help="override, from the site's cuisine vocabulary")
    ap.add_argument("--author", help="credit someone other than the site")
    ap.add_argument("--out", type=Path, default=INCOMING, help="directory to write to")
    args = ap.parse_args()

    vocab = Vocabulary.load(VOCABULARY)
    try:
        data = find_recipe_jsonld(fetch(args.url))
        recipe = build_recipe(
            data, args.url, vocab,
            category=args.category, cuisine=args.cuisine, author=args.author,
        )
    except FetchError as exc:
        print(exc, file=sys.stderr)
        return 1

    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{recipe.slug}.md"
    if path.exists():
        print(f"{path} already exists -- delete it first if you want it replaced.", file=sys.stderr)
        return 1
    path.write_text(emit(recipe), encoding="utf-8")

    print(f"Wrote {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    print(f"  {recipe.title} -- {recipe.category} / {recipe.cuisine} / {', '.join(recipe.authors)}")
    print(f"  {len(recipe.ingredient_lines())} ingredients, {len(recipe.instruction_lines())} steps")
    print("\nRead it over (sites' data has stray lines and loses ingredient groups), then:")
    print("  make import      # validate")
    print("  make import-go   # copy into recipes/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
