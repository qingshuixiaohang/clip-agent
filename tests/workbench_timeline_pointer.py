"""Regression probe: run on the project's 16s P1 source open in an Orca browser page."""

import json
import os
import subprocess
import sys


def orca(*args):
    result = subprocess.check_output([os.environ.get("ORCA_CLI_COMMAND") or "orca", *map(str, args),
                                      "--page", sys.argv[1], "--json"], encoding="utf-8", timeout=30)
    return json.loads(result)["result"]


def evaluate(js):
    return json.loads(orca("eval", "--expression", js)["result"])


def main():
    track = evaluate('''(() => {const seek = document.querySelector("#trim-seek");
      seek.scrollIntoView({block:"center"}); const r = seek.getBoundingClientRect();
      const x = Math.round(r.left + 8 + (r.width - 16) * 5 / Number(seek.max));
      const y = Math.round(r.top + r.height / 2);
      const hit = document.elementFromPoint(x, y);
      return {x, y, hit: hit?.id || hit?.className, before: seek.valueAsNumber};})()''')
    orca("mouse", "click", "--x", track["x"], "--y", track["y"])
    track["after"] = evaluate('document.querySelector("#trim-seek").valueAsNumber')
    track["can_split"] = evaluate('!document.querySelector("#trim-split").disabled')
    print(json.dumps(track), flush=True)
    assert abs(track["after"] - 5) < 0.1 and track["can_split"], (
        "Trusted click on a retained range must position the playhead and enable split"
    )


if __name__ == "__main__":
    main()
