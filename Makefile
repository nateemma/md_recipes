.PHONY: build test serve import import-go fetch migrate clean

build:          ## Build the site into build/
	.venv/bin/python -m src.build

test:           ## Run the whole test suite
	.venv/bin/python -m pytest -q

serve: build    ## Build, then serve on http://localhost:8000
	.venv/bin/python -m http.server 8000 --directory build

import:         ## Import recipes exported by RecipeScanner from ~/Downloads
	.venv/bin/python tools/import_recipes.py --dry-run

import-go:      ## As above, but actually copy them in
	.venv/bin/python tools/import_recipes.py

fetch:          ## Turn a recipe web page into incoming/<Slug>.md:  make fetch URL=https://...
	@test -n "$(URL)" || (echo 'Usage: make fetch URL=https://... [CATEGORY=Dinner] [CUISINE=American] [AUTHOR="..."]' && exit 1)
	.venv/bin/python tools/fetch_recipe.py "$(URL)" \
		$(if $(CATEGORY),--category "$(CATEGORY)") $(if $(CUISINE),--cuisine "$(CUISINE)") \
		$(if $(AUTHOR),--author "$(AUTHOR)") $(ARGS)

migrate:        ## Re-run the one-time corpus migration (writes to recipes/)
	.venv/bin/python tools/migrate_corpus.py --dry-run

clean:
	rm -rf build
