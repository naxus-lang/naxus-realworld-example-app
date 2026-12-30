"""Test the actual shared DTO, including incremental rebuilds of both consumers."""
from pathlib import Path
from tempfile import TemporaryDirectory

import boundaries
from check_codes import browser_probe
from check_workspace import EXPECTED, PROFILES, build, cli, probe_workspace, run, success

ENTRY = """import { TagsDto } from "contracts/tags-dto";

class App {
  read(populated: boolean): List<string> {
    let values = new List<string> {};
    if (populated) {
      values.add("日本語");
      values.add("Naxus");
      values.add("日本語");
    }
    return values;
  }

  make(populated: boolean): TagsDto {
    return new TagsDto { tags: this.read(populated) };
  }

  run() {
    let first = this.make(true);
    let second = this.make(false);
    console.log(second.tags.length());
    second.tags.add("別");
    console.log(first.tags.length());
    console.log(first.tags[0]);
    console.log(first.tags[1]);
    console.log(first.tags[2]);
    console.log(second.tags[0]);
    return 0.0;
  }
}
"""


def both(root, expected):
    boundaries.check(root)
    for app in boundaries.APPS:
        success(cli(root, app, "check"))
        for profile in PROFILES:
            build(root, app, profile)
            run(root, app, profile, expected)


def entry(root, app, source):
    folder = root / boundaries.MEMBERS[app]
    if app == "client":
        browser_probe(folder, source)
    else:
        (folder / "main.nx").write_text(source)


def probe(root):
    probe_workspace(root)
    both(root, EXPECTED)
    path = root / "packages/contracts/src/tags-dto.nx"
    original = path.read_text()
    path.write_text(original.replace("tags:", "labels:"))
    for app in boundaries.APPS:
        for args in (["check"], ["build"], ["build", "--release"]):
            result = cli(root, app, *args)
            if result.returncode != 1 or "unknown field" not in result.stdout:
                raise ValueError((app, args, result))
    path.write_text(original)
    both(root, EXPECTED)
    print("Both consumers rejected the incompatible contract and recovered")

    for app in boundaries.APPS:
        entry(root, app, ENTRY)
    both(root, ["0", "3", "日本語", "Naxus", "日本語", "別"])
    print("Empty, independent and ordered lists with duplicates OK in all four builds")
    for app in boundaries.APPS:
        entry(root, app, ENTRY.replace("return new TagsDto { tags: this.read(populated) };",
                                       "let items = this.read(populated); return new TagsDto { tags: items };"))
        result = cli(root, app, "check")
        if result.returncode != 1 or "expected fresh list field" not in result.stdout:
            raise ValueError((app, result))
        print(app, "rejected a named list")


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        probe(Path(temp).resolve())
