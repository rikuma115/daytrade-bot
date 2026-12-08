"""朝の準備（判断はしない。プログラムだけで完結する）。

  python -m morning.auto

  1. 朝の資料を作る（開示と、前日に大きく動いた銘柄。全上場企業が対象）
  2. 空売りの研究の候補（前日+10%以上）を picks/<日付>.json に書く
  3. GitHub に保存する → それを合図にボットが起動し、スマホに「今日の候補」が届く
休場日は何もしない。資料づくりが失敗しても、空の picks を保存してボットは起動させる。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess

from morning.gather import BRIEFS, JST, ROOT, build, is_trading_day, market_lines


def git(*a, check=True):
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=check)


def main():
    now = dt.datetime.now(JST)
    d = now.date()
    if not is_trading_day(d):
        print(f"{d} 休場日")
        return
    git("pull", "-q", "--rebase", "origin", "main", check=False)
    view, fade, err = "", [], ""
    try:
        build(d, now)
        cands = json.loads((BRIEFS / f"{d}.candidates.json").read_text(encoding="utf-8"))
        for c in cands:
            m = re.search(r"（開示なし）前日 ([+-][0-9.]+)%", c.get("titles", ""))
            if m and float(m.group(1)) >= 10:
                fade.append({"code": c["code"], "name": c["name"], "prev_ret": float(m.group(1)) / 100,
                             "prev_close": c["prev_close"]})
    except Exception as e:  # noqa: BLE001
        err = f"資料づくりに失敗: {type(e).__name__}: {e}"[:200]
    try:
        keep = ("S&P500", "ナスダック", "日経平均先物", "ドル円")
        view = "、".join(re.sub(r"^- (.+?): .*?前日比 ([+-][0-9.]+%).*$", r"\1 \2", l)
                        for l in market_lines() if any(k in l for k in keep))
    except Exception:  # noqa: BLE001
        view = "（海外市場の数字を取得できず）"
    picks = {"date": str(d), "mode": "rules", "market_view": (view + (f" / {err}" if err else ""))[:118],
             "picks": [], "fade_candidates": fade}
    p = ROOT / "picks" / f"{d}.json"
    p.write_text(json.dumps(picks, ensure_ascii=False, indent=1), encoding="utf-8")
    files = ["picks", "morning/briefs", "morning/movers_universe.tsv", "morning/movers_liquid.txt"]
    git("add", *[f for f in files if (ROOT / f).exists()])
    git("commit", "-q", "-m", f"朝の準備 {d}（空売りの研究の候補 {len(fade)}社）", check=False)
    for _ in range(4):
        if git("pull", "--rebase", "-q", "origin", "main", check=False).returncode == 0 and \
           git("push", "-q", "origin", "main", check=False).returncode == 0:
            print(f"{d}: 候補 {len(fade)}社を保存しました" + (f"（{err}）" if err else ""))
            return
    print(f"{d}: GitHub に保存できませんでした")


if __name__ == "__main__":
    main()
