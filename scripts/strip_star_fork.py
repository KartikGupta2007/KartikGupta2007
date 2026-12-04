"""Remove the total-stars and total-forks counters from github-profile-3d-contrib cards.

The action has no setting to hide them. Each counter is an octicon group (scale(2)) followed
by a bold count, so both are removed together. Usage: python strip_star_fork.py FILE...
"""

import re
import sys

STAR_PATH = r"M8 \.25"
FORK_PATH = r"M5 3\.25"
COUNTER = re.compile(
    r'<g transform="translate\([^)]*\), scale\(2\)"><path [^>]*d="(?:%s|%s)[^"]*"[^>]*></path></g>'
    r"<text [^>]*>[^<]*<title>[^<]*</title></text>" % (STAR_PATH, FORK_PATH)
)

for path in sys.argv[1:]:
    with open(path) as f:
        svg = f.read()
    svg, removed = COUNTER.subn("", svg)
    if removed != 2:
        # The card layout changed upstream: fail loudly instead of publishing a half-edited card.
        sys.exit(f"{path}: expected 2 counters (stars, forks), found {removed}")
    with open(path, "w") as f:
        f.write(svg)
