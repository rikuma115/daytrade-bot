"""朝の資料づくり。Claude が読むのは、ここで作る短い資料だけ（プランの利用枠の節約のため）。

2段階で作る（Claude が読む量を減らすため）:
  python -m morning.gather                    ① 全上場企業の開示の「題名一覧」を morning/briefs/<日付>.md に作る
  python -m morning.gather --detail 6976,3436 ② 選んだ銘柄（最大15社）の本文の冒頭を <日付>.detail.md に作る
  python -m morning.gather --date 2026-11-06  過去の日で試す（--detail と組み合わせてもよい）

① の対象: 前の営業日 15:25 より後〜今朝までの開示のうち、株価を動かしやすい種類（決算、業績修正、配当、
   自社株買い、TOB、株式分割、提携、受注、承認 など）。
   売買できる銘柄だけ: 100株を資金（config.toml の capital）で買えて、過去20日の平均売買代金が3,000万円以上
休場日（土日祝、年末年始）は資料を作らずに終了する。
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "experiments"))
from exp2_disclosures import KINDS, _get, fetch_list  # noqa: E402

BRIEFS = ROOT / "morning" / "briefs"
JST = dt.timezone(dt.timedelta(hours=9))
MARKETS = {"^GSPC": "S&P500", "^IXIC": "ナスダック", "^SOX": "米半導体指数", "USDJPY=X": "ドル円",
           "NIY=F": "日経平均先物（CME円建て）", "^N225": "日経平均（前日終値）"}
MIN_TURNOVER = 3e7
MAX_DETAIL = 15
TEXT_CHARS = 1800
# 題名にこれらを含む開示を対象にする（KINDS に加えて）
EXTRA_KINDS = ("株式分割", "公開買付", "提携", "受注", "承認", "月次", "増配", "特別配当", "株主優待",
               "上方修正", "下方修正", "新製品", "買収", "子会社化", "特許", "契約締結", "治験")
# 定例の報告など、株価をほとんど動かさない開示は除く
NOISE = ("訂正", "取得状況", "取得結果", "取得終了", "消却")
# 本文を読むときに優先する開示（先頭ほど優先）
DOC_PRIORITY = ("業績予想", "業績修正", "上方修正", "下方修正", "公開買付", "決算短信", "配当", "自己株式")


def is_trading_day(d: dt.date) -> bool:
    import jpholiday
    if d.weekday() >= 5 or jpholiday.is_holiday(d):
        return False
    return not ((d.month == 12 and d.day == 31) or (d.month == 1 and d.day <= 3))


def prev_trading_day(d: dt.date) -> dt.date:
    p = d - dt.timedelta(days=1)
    while not is_trading_day(p):
        p -= dt.timedelta(days=1)
    return p


def market_lines() -> list[str]:
    import yfinance as yf
    out = []
    for t, name in MARKETS.items():
        try:
            d = yf.download(t, period="7d", interval="1d", progress=False, auto_adjust=False)
            d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
            c = d["Close"].dropna()
            out.append(f"- {name}: {c.iloc[-1]:,.2f}（前日比 {(c.iloc[-1] / c.iloc[-2] - 1) * 100:+.2f}%、{c.index[-1].date()}）")
        except Exception as e:  # noqa: BLE001
            out.append(f"- {name}: 取得できず（{type(e).__name__}）")
    return out


def disclosures(d: dt.date, now: dt.datetime) -> pd.DataFrame:
    prev = prev_trading_day(d)
    lo = dt.datetime.combine(prev, dt.time(15, 25))
    hi = min(now.replace(tzinfo=None), dt.datetime.combine(d, dt.time(8, 59)))
    rows, day = [], prev
    while day <= d:
        for x in fetch_list(day, use_cache=False):   # 朝は必ず最新を取り直す
            t = dt.datetime.fromisoformat(x["pubdate"])
            title = x["title"]
            if (lo < t <= hi and any(k in title for k in KINDS + EXTRA_KINDS)
                    and not any(k in title for k in NOISE)):
                rows.append({"code": x["company_code"][:4], "name": x["company_name"], "title": title,
                             "pubdate": x["pubdate"], "url": x["document_url"].split("rd.php?")[-1]})
        day += dt.timedelta(days=1)
    return pd.DataFrame(rows)


def liquidity(codes: list[str], d: dt.date) -> pd.DataFrame:
    import yfinance as yf
    if not codes:
        return pd.DataFrame()
    px = yf.download([f"{c}.T" for c in codes], period="2mo", interval="1d", progress=False,
                     auto_adjust=False, group_by="ticker", threads=True)
    rows = []
    for c in codes:
        t = f"{c}.T"
        if t not in px.columns.get_level_values(0):
            continue
        p = px[t].dropna(subset=["Close"])
        p = p[[i.date() < d for i in p.index]].tail(20)
        if len(p) < 10:
            continue
        rows.append({"code": c, "prev_close": float(p["Close"].iloc[-1]),
                     "turnover": float((p["Close"] * p["Volume"]).mean())})
    return pd.DataFrame(rows)


def pdf_head(url: str) -> str:
    from pypdf import PdfReader
    try:
        rd = PdfReader(io.BytesIO(_get(url)))
        txt = "\n".join((pg.extract_text() or "") for pg in rd.pages[:2])
        txt = " ".join(txt.split())
        # PDF から取り出すと日本語の文字の間に空白が入るので詰める（読む量を減らす）
        txt = re.sub(r"(?<=[^\x00-\x7f]) (?=[^\x00-\x7f])", "", txt)
        txt = re.sub(r"(?<=[^\x00-\x7f]) (?=[0-9,.%△▲()（）])|(?<=[0-9,.%]) (?=[^\x00-\x7f])", "", txt)
        return txt[:TEXT_CHARS]
    except Exception as e:  # noqa: BLE001
        return f"（本文を読めませんでした: {type(e).__name__}）"


MOVERS = ROOT / "morning" / "movers_universe.tsv"
MAX_MOVERS = 20
LIQUID = ROOT / "morning" / "movers_liquid.txt"   # 売買代金の条件を満たした銘柄（1週間ごとに作り直す）
MIN_PRICE_MOVERS = 200   # 株価が低すぎる銘柄は、1円の動きで1〜2%動いて売買の損が大きいので除く


def _movers_universe() -> dict[str, str]:
    out = {}
    if MOVERS.exists():
        for line in MOVERS.read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                code, name = line.split("\t", 1)
                out[code] = name
    return out


def _grow_universe(rows):
    """開示に出てきた銘柄（売買代金の条件を満たしたもの）を、値動きを見る対象に追加していく。"""
    uni = _movers_universe()
    new = {r.code: r.name for r in rows.itertuples() if r.code not in uni}
    if new:
        with MOVERS.open("a", encoding="utf-8") as f:
            for code, name in sorted(new.items()):
                f.write(f"{code}\t{name}\n")


def movers(d: dt.date, cap: int, exclude: set[str]) -> pd.DataFrame:
    """前の営業日に、大きく値上がり・値下がりした銘柄や、出来高が急に増えた銘柄（開示がないもの）。"""
    import yfinance as yf
    uni = _movers_universe()
    codes = [c for c in uni if c not in exclude]
    # 約4,500銘柄を毎朝全部調べると時間がかかるので、売買代金の条件を満たした銘柄の一覧を1週間使い回す
    full_scan = True
    if LIQUID.exists():
        head, *liquid = LIQUID.read_text(encoding="utf-8").split()
        if (d - dt.date.fromisoformat(head)).days < 7:
            codes = [c for c in codes if c in set(liquid)]
            full_scan = False
    if not codes:
        return pd.DataFrame()
    # 約4,000銘柄あるので、400銘柄ずつに分けて取得する（一度に取ると失敗しやすい）
    frames = {}
    for i in range(0, len(codes), 400):
        chunk = codes[i:i + 400]
        try:
            px = yf.download([f"{c}.T" for c in chunk], period="2mo", interval="1d", progress=False,
                             auto_adjust=False, group_by="ticker", threads=True)
        except Exception:  # noqa: BLE001
            continue
        for c in chunk:
            if f"{c}.T" in px.columns.get_level_values(0):
                frames[c] = px[f"{c}.T"]
    prev = prev_trading_day(d)
    rows, liquid = [], []
    for c in codes:
        if c not in frames:
            continue
        p = frames[c].dropna(subset=["Close", "Volume"])
        p = p[[i.date() <= prev for i in p.index]]
        if len(p) < 21 or p.index[-1].date() != prev:
            continue
        last, before = p.iloc[-1], p.iloc[-21:-1]
        avg_vol = before["Volume"].mean()
        turnover = float((before["Close"] * before["Volume"]).mean())
        if turnover >= MIN_TURNOVER * 0.5:
            liquid.append(c)
        ret = float(last["Close"] / p["Close"].iloc[-2] - 1)
        # 前日+10%以上（空売りの研究の候補）は、研究用の売買が1銘柄10万円分なので、株価の上限をかけない
        too_expensive = last["Close"] * 100 > cap and ret < 0.10
        if avg_vol <= 0 or turnover < MIN_TURNOVER or too_expensive or last["Close"] < MIN_PRICE_MOVERS:
            continue
        vr = float(last["Volume"] / avg_vol)
        if (abs(ret) >= 0.05 and vr >= 2) or vr >= 4:
            rows.append({"code": c, "name": uni[c], "ret": ret, "vol_ratio": vr,
                         "prev_close": float(last["Close"]), "turnover": turnover})
    if full_scan and liquid:
        LIQUID.write_text(f"{d}\n" + "\n".join(sorted(liquid)) + "\n", encoding="utf-8")
    m = pd.DataFrame(rows)
    if m.empty:
        return m
    m = m.sort_values("vol_ratio", ascending=False)
    # 前日+10%以上の銘柄は、空売りの研究（行き過ぎた上昇の反落）に使うので、上位20社に入らなくても全部載せる
    return pd.concat([m.head(MAX_MOVERS), m.iloc[MAX_MOVERS:][m.iloc[MAX_MOVERS:]["ret"] >= 0.10]])


def _capital() -> int:
    import tomllib
    return int(tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))["money"]["capital"])


def build(d: dt.date, now: dt.datetime) -> Path | None:
    """① 題名一覧。"""
    if not is_trading_day(d):
        print(f"{d} は休場日です。資料は作りません。")
        return None
    cap = _capital()
    disc = disclosures(d, now)
    cands = pd.DataFrame()
    if len(disc):
        liq = liquidity(sorted(disc["code"].unique()), d)
        if len(liq):
            g = disc.groupby("code").agg(name=("name", "first"), titles=("title", " / ".join),
                                          urls=("url", list), pubdate=("pubdate", "min")).reset_index()
            cands = g.merge(liq, on="code")
            cands = cands[(cands["turnover"] >= MIN_TURNOVER) & (cands["prev_close"] * 100 <= cap)]
            cands = cands.sort_values("turnover", ascending=False)
    lines = [f"# {d} 朝の資料①: 開示の題名一覧（作成 {now:%H:%M}）", "",
             "## 前夜の海外市場と為替", *market_lines(), "",
             f"## 開示（前の営業日 15:25 〜 今朝）: {len(cands)}社",
             f"条件: 100株を{cap / 10000:.0f}万円以内で買える / 過去20日の平均売買代金 {MIN_TURNOVER / 1e4:,.0f}万円以上。売買代金の多い順",
             "形式: コード 社名 | 前日終値（100株の金額）| 平均売買代金 | 開示の題名", ""]
    mv = pd.DataFrame()
    try:
        if len(cands):
            _grow_universe(cands)
        mv = movers(d, cap, set(cands["code"]) if len(cands) else set())
    except Exception as e:  # noqa: BLE001
        print(f"前日に動いた銘柄を取得できませんでした: {type(e).__name__}")
    for r in cands.itertuples():
        titles = r.titles if len(r.titles) <= 140 else r.titles[:140] + "…"
        lines.append(f"- {r.code} {r.name} | {r.prev_close:,.0f}円（{r.prev_close * 100 / 10000:,.1f}万円）"
                     f" | {r.turnover / 1e8:,.1f}億円 | {titles}")
    lines += ["", f"## 前日に大きく動いた銘柄（開示なし）: {len(mv)}社",
              "条件: 前日の値動き±5%以上かつ出来高が20日平均の2倍以上、または出来高4倍以上。出来高倍率の大きい順",
              "形式: コード 社名 | 前日終値（100株の金額）| 前日の値動き・出来高倍率 | 平均売買代金", ""]
    for r in mv.itertuples():
        lines.append(f"- {r.code} {r.name} | {r.prev_close:,.0f}円（{r.prev_close * 100 / 10000:,.1f}万円）"
                     f" | 前日 {r.ret * 100:+.1f}%・出来高{r.vol_ratio:.1f}倍 | {r.turnover / 1e8:,.1f}億円")
    if len(mv):
        mv = mv.assign(titles=[f"（開示なし）前日 {x * 100:+.1f}%・出来高{v:.1f}倍" for x, v in zip(mv["ret"], mv["vol_ratio"])],
                       pubdate="", urls=[[] for _ in range(len(mv))])
        cands = pd.concat([cands, mv[["code", "name", "titles", "urls", "pubdate", "prev_close", "turnover"]]],
                          ignore_index=True)
    BRIEFS.mkdir(parents=True, exist_ok=True)
    path = BRIEFS / f"{d}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    (BRIEFS / f"{d}.candidates.json").write_text(
        cands.drop(columns=["urls"]).to_json(orient="records", force_ascii=False), encoding="utf-8")
    (BRIEFS / f"{d}.urls.json").write_text(
        json.dumps(dict(zip(cands["code"], cands["urls"])) if len(cands) else {}, ensure_ascii=False), encoding="utf-8")
    print(f"資料①: {path}（開示 {len(cands) - len(mv)}社＋前日に動いた {len(mv)}社、{len(path.read_text()) / 1000:.0f}千文字）")
    return path


def detail(d: dt.date, codes: list[str]) -> Path:
    """② 選んだ銘柄の本文の冒頭。"""
    codes = codes[:MAX_DETAIL]
    cands = {c["code"]: c for c in json.loads((BRIEFS / f"{d}.candidates.json").read_text(encoding="utf-8"))}
    urls = json.loads((BRIEFS / f"{d}.urls.json").read_text(encoding="utf-8"))
    lines = [f"# {d} 朝の資料②: 本文の冒頭（{len(codes)}社）", ""]
    for code in codes:
        if code not in cands:
            lines += [f"## {code}: 資料①の候補にない", ""]
            continue
        c = cands[code]
        us = urls.get(code, [])
        titles = c["titles"].split(" / ")
        order = sorted(range(len(us)), key=lambda i: next(
            (k for k, w in enumerate(DOC_PRIORITY) if w in titles[i]), len(DOC_PRIORITY)) if i < len(titles) else 99)
        lines += [f"## {code} {c['name']}", f"- 開示: {c['titles']}（{c['pubdate']}）",
                  f"- 前日終値 {c['prev_close']:,.1f}円 / 平均売買代金 {c['turnover'] / 1e8:,.1f}億円"]
        if not us:
            lines.append("- 開示なし（前日の値動きで候補になった銘柄）。理由はニュースで確認する")
        for i in order[:2]:
            lines.append(f"- 本文（{titles[i] if i < len(titles) else ''}）: {pdf_head(us[i])}")
        lines.append("")
    path = BRIEFS / f"{d}.detail.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"資料②: {path}（{len(codes)}社、{len(path.read_text()) / 1000:.0f}千文字）")
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--detail", help="本文を読む銘柄コード（カンマ区切り、最大15社）")
    a = ap.parse_args()
    now = dt.datetime.now(JST)
    if a.date:
        d = dt.date.fromisoformat(a.date)
        now = dt.datetime.combine(d, dt.time(8, 0), JST)
    else:
        d = now.date()
    if a.detail:
        detail(d, [c.strip() for c in a.detail.split(",") if c.strip()])
    else:
        build(d, now)


if __name__ == "__main__":
    main()
