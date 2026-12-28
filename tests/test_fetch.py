"""tools/fetch_recipe.py: schema.org Recipe JSON-LD -> a corpus file.

The pages here are made up. What is asserted is that the output is a file the
corpus would accept, written in the corpus's own conventions for web recipes.
"""

import importlib.util
import json
from datetime import datetime

import pytest

from .conftest import ROOT
from src.parser import parse
from src.vocabulary import Vocabulary

_spec = importlib.util.spec_from_file_location("fetch_recipe", ROOT / "tools" / "fetch_recipe.py")
fetch_recipe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fetch_recipe)

VOCAB = Vocabulary.load(ROOT / "data" / "vocabulary.json")
URL = "https://www.example.com/skillet-pie"
NOW = datetime(2026, 12, 28, 9, 20)


def page(*blocks) -> str:
    scripts = "".join(
        f'<script type="application/ld+json">{b if isinstance(b, str) else json.dumps(b)}</script>'
        for b in blocks
    )
    return f"<html><head>{scripts}</head><body>Ignored</body></html>"


RECIPE = {
    "@type": "Recipe",
    "name": "Skillet Pie &amp; Pickles",
    "description": "A <b>weeknight</b> pie.",
    "publisher": {"@type": "Organization", "name": "Example Kitchen"},
    "totalTime": "PT1H10M",
    "recipeYield": ["6", "6 servings"],
    "recipeCategory": ["Entree", "dinner"],
    "recipeCuisine": "American",
    "recipeIngredient": ["1 lb. beef", "  2 cups   onion ", ""],
    "recipeInstructions": [
        {"@type": "HowToStep", "text": "Brown the beef."},
        {"@type": "HowToStep", "text": "Add  the onion."},
    ],
}


def build(data=RECIPE, **kw):
    return fetch_recipe.build_recipe(data, URL, VOCAB, now=NOW, **kw)


def test_finds_recipe_inside_a_graph_after_a_broken_block():
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, RECIPE]}
    found = fetch_recipe.find_recipe_jsonld(page("{not json", graph))
    assert found["name"] == RECIPE["name"]


def test_a_page_without_recipe_data_says_so():
    with pytest.raises(fetch_recipe.FetchError, match="No schema.org Recipe"):
        fetch_recipe.find_recipe_jsonld(page({"@type": "Article"}))


def test_fields_follow_the_corpus_conventions_for_web_recipes():
    r = build()
    assert r.title == "Skillet Pie & Pickles"
    assert r.slug == "SkilletPiePickles"
    assert r.summary == r.title
    assert r.category == "Dinner"  # matched case-insensitively, skipping 'Entree'
    assert r.cuisine == "American"
    assert r.authors == ["Example Kitchen"]
    assert r.total_time_raw == "70 minutes"
    assert r.servings == "6 servings"
    assert r.headnote == f"A weeknight pie.\n\nAdapted from: <{URL}>"
    assert r.ingredient_lines() == ["1 lb. beef", "2 cups onion"]
    assert r.instruction_lines() == ["Brown the beef.", "Add the onion."]


def test_output_parses_back_to_the_same_recipe():
    from src.emitter import emit

    text = emit(build())
    back = parse(text, source_path="SkilletPiePickles.md")
    assert back.slug == "SkilletPiePickles"
    assert back.category == "Dinner"
    assert back.authors == ["Example Kitchen"]
    assert back.instruction_lines() == ["Brown the beef.", "Add the onion."]
    assert VOCAB.check_category("x", back.category) == []
    assert VOCAB.check_cuisine("x", back.cuisine) == []


def test_sections_become_labelled_groups():
    data = dict(RECIPE, recipeInstructions=[
        {"@type": "HowToSection", "name": "Sauce", "itemListElement": [
            {"@type": "HowToStep", "text": "Whisk."}]},
        {"@type": "HowToSection", "name": "Pie", "itemListElement": [
            {"@type": "HowToStep", "text": "Bake."}]},
    ])
    groups = build(data).instructions
    assert [g.label for g in groups] == ["Sauce", "Pie"]
    assert [g.items for g in groups] == [["Whisk."], ["Bake."]]


def test_unmatched_category_asks_rather_than_guesses():
    data = dict(RECIPE, recipeCategory=["Entree"], recipeCuisine=[])
    with pytest.raises(fetch_recipe.FetchError) as err:
        build(data)
    assert "--category" in str(err.value) and "--cuisine" in str(err.value)
    r = build(data, category="Dinner", cuisine="American")
    assert (r.category, r.cuisine) == ("Dinner", "American")


@pytest.mark.parametrize("data, expected", [
    ({"totalTime": "PT45M"}, "45 minutes"),
    ({"totalTime": "PT2H"}, "2 hours"),
    ({"prepTime": "PT15M", "cookTime": "PT1H"}, "75 minutes"),
    ({}, ""),
])
def test_total_time(data, expected):
    assert fetch_recipe.total_time(data) == expected


def test_site_name_falls_back_to_the_domain():
    assert fetch_recipe.site_name({}, "https://www.halfbakedharvest.com/x") == "Halfbakedharvest"
