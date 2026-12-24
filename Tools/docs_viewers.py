"""MkDocs hook (mkdocs.yml, `hooks`): one docs page per example viewer, listed in the menu under Viewers.

The list is Tools/example_data.json: every example with a "title" and a "viewer" gets a page
Viewers/<name>/ that shows its web page in a frame, so a new example appears in the menu by itself.
The web pages are at viewer/<name>/, where `get_example_data.py --site` puts them.
"""

import html
import json
import os

from mkdocs.structure.files import File

MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "example_data.json")
SECTION = "Viewers"

PAGE = """---
title: {title_json}
hide:
  - toc
---
<style>
  .md-main__inner {{ max-width: none; }}
  .md-content__inner {{ padding-bottom: 0; }}
  .md-content__inner > h1 {{ margin-bottom: .3rem; }}
  .viewer-frame {{ display: block; width: 100%; height: calc(100vh - 12rem); min-height: 480px; border: 0; background: #000; }}
</style>

# {title}

{description}{credit} <a href="{src}" target="_blank">Open full page</a> · [What to cite](../References.md#example-data)

<iframe class="viewer-frame" src="{src}" title="{title} viewer" allow="fullscreen" allowfullscreen></iframe>
"""


def viewers():
    """[(page path in the docs, example)] in the order of the list."""
    with open(MANIFEST, encoding="utf-8") as fh:
        examples = json.load(fh)["examples"]
    return [(f"Viewers/{name.replace('_', '-')}.md", ex) for name, ex in examples.items()
            if ex.get("viewer") and ex.get("title")]


def page(path, ex):
    slug = os.path.basename(path)[:-len(".md")]
    return PAGE.format(title=html.escape(ex["title"]), title_json=json.dumps(ex["title"]), description=ex["description"],
                       credit=f" *{ex['credit']}.*" if ex.get("credit") else "",
                       src=f"../../viewer/{slug}/index.html")


def on_config(config):
    section = next(item[SECTION] for item in config.nav if isinstance(item, dict) and SECTION in item)
    section.extend({ex["title"]: path} for path, ex in viewers())
    return config


def on_files(files, config):
    for path, ex in viewers():
        files.append(File.generated(config, path, content=page(path, ex)))
    return files
