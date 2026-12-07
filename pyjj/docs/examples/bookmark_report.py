# fixture: topics
"""A JSON report of every bookmark: its commit, subject and files.

The CTF challenge `report` (pyjj-cli/challenges/c_report.py) ported to
`pyjj.next`. Ids are strings already, so the report needs no
conversions.
"""

import json

from pyjj import next as jj

repo = jj.open()
report = {
    name: {
        "commit": bookmark.target.id.short(12),
        "subject": bookmark.target.subject,
        "files": sorted(bookmark.target.tree),
    }
    for name, bookmark in sorted(repo.bookmarks.items())
}
print(json.dumps(report, indent=2))
