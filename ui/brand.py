"""The build's own look: its name and tagline, and logo.png beside this file (its colours are in index.html's :root).
What is typed in Settings goes to <colibri's home>/brand.json, which an update does not touch, and wins. Standard
library only."""
import json
import os
import re
import tempfile

import tools

NAME, TAGLINE = "Nightjar", "Cybanetix"
LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png")
WORDS = {"name": 40, "tagline": 120}


def home():
    tools.skills()      # puts colibri's own modules on the path
    from setup_flow import setup_home
    return setup_home()


def typed():
    try:
        with open(os.path.join(home(), "brand.json"), encoding="utf-8") as f:
            return clean(json.load(f))
    except (OSError, ValueError):
        return {}


def clean(d):
    out = {k: re.sub(r"\s+", " ", d[k]).strip()[:n] for k, n in WORDS.items()
           if isinstance(d, dict) and isinstance(d.get(k), str)}
    return {k: v for k, v in out.items() if v}


def brand():
    return dict({"name": NAME, "tagline": TAGLINE}, **typed())


def set_brand(d):
    """the name and tagline typed on the page; an empty one goes back to the build's"""
    os.makedirs(home(), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=home())
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(clean(dict(typed(), **{k: d[k] for k in WORDS if isinstance(d.get(k), str)})), f, ensure_ascii=False)
    os.replace(tmp, os.path.join(home(), "brand.json"))
    return brand()
