"""Negative controls for pairing and gates. Does not start a browser or a DB."""
import copy
import unittest
from report import CONTRACTS, DIFFERENT, NAMES, ROUTES, stats, validate_rows, validate_run


def builds():
    rows = [dict(kind="start", case="build", rounds=2), dict(kind="startup", case="js-yaml")]
    for i in (-1, 0, 1):
        for case in ("new", "repeat"):
            names = ["angular", "naxus"]
            for pos, name in enumerate(names[::-1] if i%2 else names):
                rows.append(dict(kind="build", case=case, variant=name, i=i, pos=pos, ms=i+2))
    rows.append(dict(kind="end", case="build"))
    return [dict(r, stamp=i) for i, r in enumerate(rows)]


class Pairing(unittest.TestCase):
    def test_excludes_warmup(self):
        pairs = validate_rows(builds(), "build", 2)
        self.assertEqual(len(pairs), 4)
        self.assertTrue(all(k[2] >= 0 for k in pairs))
        self.assertTrue(all(pair[0]["variant"] == "angular" for pair in pairs.values()))

    def test_missing_or_duplicate(self):
        for what in ("missing", "duplicate", "end"):
            rows = builds()
            if what == "missing":
                rows.pop(6)
            if what == "duplicate":
                rows.insert(6, copy.copy(rows[6]))
            if what == "end":
                rows.pop()
            with self.assertRaises(AssertionError):
                validate_rows(rows, "build", 2)

    def test_order(self):
        for field, val in [("variant", "naxus"), ("pos", 1), ("i", 1), ("case", "newer")]:
            rows = builds()
            rows[6][field] = val
            with self.assertRaises(AssertionError):
                validate_rows(rows, "build", 2)

    def test_gate(self):
        rows = [dict(kind="start", case="resource", rounds=6), dict(kind="startup", case="js-yaml")]
        for case in sorted(CONTRACTS):
            common = case not in DIFFERENT
            rows.append(dict(kind="contract", case=case, match=common, angular="a", naxus="a" if common else "b"))
        for case in sorted(ROUTES):
            for name in NAMES:
                rows.append(dict(kind="first", case=case, variant=name))
                rows.append(dict(kind="anonymous", case=case, variant=name, identical=True))
        rows.extend([dict(kind="database", records=2), dict(kind="end", case="resource")])
        rows = [dict(r, stamp=i) for i, r in enumerate(rows)]
        validate_run(rows, "resource", 6)
        for index, field, val in [(2, "naxus", "wrong"), (-3, "identical", False), (-2, "records", 1),
                                  (-2, "stamp", 0), (-2, "kind", "failure")]:
            broken = copy.deepcopy(rows)
            broken[index][field] = val
            with self.assertRaises(AssertionError):
                validate_run(broken, "resource", 6)

    def test_statistics(self):
        r = stats([1, 4, 100], [3, 8, 101])
        self.assertEqual((r["paired"], r["delta"], r["percent"]), (2, 4, 100))
        self.assertEqual(stats(list(range(1, 21)), list(range(1, 21)))["angular_p95"], 19)
        self.assertIsNone(stats([0], [1])["percent"])
        for a, b in [([1], [1, 2]), ([], []), ([1], [-1]), ([1], [float("nan")])]:
            with self.assertRaises(AssertionError):
                stats(a, b)


if __name__ == "__main__":
    unittest.main()
