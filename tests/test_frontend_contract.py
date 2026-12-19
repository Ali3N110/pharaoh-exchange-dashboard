"""Every column a chart reads (daily series and weekly formulas) must exist in the published JSON.

Also: every chart placed in index.html has a spec, and every spec is placed on the page.
"""
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "assets", "app.js")
DATA = os.path.join(ROOT, "data")

SPEC_START = re.compile(r"^\s{4}(\w+): \{ file: '(\w+)'", re.M)


def chart_specs():
    src = open(APP, encoding="utf-8").read()
    body = src[src.index("const SPECS"):]
    starts = list(SPEC_START.finditer(body))
    specs = {}
    for i, m in enumerate(starts):
        block = body[m.start(): starts[i + 1].start() if i + 1 < len(starts) else len(body)]
        block = block.split("\n  };", 1)[0]           # stop at the end of SPECS
        path = re.search(r"path: '(\w+)'", block)
        keys = set(re.findall(r"\bk: '(\w+)'", block)) | set(re.findall(r"\bA\('(\w+)'", block))
        end = re.search(r"endKey: '(\w+)'", block)
        specs[m.group(1)] = dict(file=m.group(2), path=path.group(1) if path else None,
                                 keys=keys, end=end.group(1) if end else None, auto="auto: true" in block)
    return specs


class FrontendContract(unittest.TestCase):
    def test_specs_parsed(self):
        self.assertGreaterEqual(len(chart_specs()), 22)

    def test_every_chart_column_exists(self):
        problems, cache = [], {}
        for cid, s in chart_specs().items():
            f = cache.setdefault(s["file"], json.load(open(os.path.join(DATA, s["file"] + ".json"), encoding="utf-8")))
            block = f.get(s["path"]) if s["path"] else f
            if not isinstance(block, dict) or "dates" not in block:
                problems.append(f"{cid}: {s['file']}.json has no '{s['path'] or 'dates'}' block")
                continue
            n = len(block["dates"])
            if s["auto"]:
                keys = [k for k in block if k != "dates"]
                if not keys:
                    problems.append(f"{cid}: no series in {s['file']}.{s['path']}")
            else:
                keys = s["keys"]
            for k in keys:
                if k not in block:
                    problems.append(f"{cid}: column '{k}' missing in {s['file']}.json{'/' + s['path'] if s['path'] else ''}")
                elif len(block[k]) != n:
                    problems.append(f"{cid}: column '{k}' has {len(block[k])} rows, dates has {n}")
            if s["end"] and s["end"] not in f:
                problems.append(f"{cid}: endKey '{s['end']}' missing in {s['file']}.json")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_page_places_every_chart(self):
        html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        placed = [c for g in re.findall(r'data-charts="([^"]+)"', html) for c in g.split(",")]
        specs = set(chart_specs())
        self.assertEqual(len(placed), len(set(placed)), "a chart is placed twice")
        self.assertEqual(set(placed), specs)


if __name__ == "__main__":
    unittest.main()
