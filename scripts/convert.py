"""
横瀬川流域 土砂災害警戒区域マップ - データ変換スクリプト

raw/ に置いた国土数値情報の zip（そのまま）を読み、
横瀬町とその周辺の範囲で切り出して data/ に GeoJSON と FlatGeobuf を出力する。

  - 土砂災害警戒区域 (A33)  … 必須
  - 河川 (W05)              … あれば使う（流域の表示用）
  - 行政区域 (N03)          … あれば使う（横瀬町の境界表示用）

使い方:  python scripts/convert.py
"""
import glob
import json
import os
import sys
import zipfile

import geopandas as gpd
import pandas as pd
from shapely.geometry import box

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "raw")
OUT = os.path.join(ROOT, "data")

# 横瀬町とその周辺（横瀬川流域〜荒川合流部を含む範囲）  経度・緯度
BBOX = (139.06, 35.92, 139.20, 36.03)

PHENOMENON = {"1": "急傾斜地の崩壊", "2": "土石流", "3": "地すべり"}
ZONE = {"1": "土砂災害警戒区域", "2": "土砂災害特別警戒区域"}


def norm_code(v):
    """1, 1.0, '1', '01' などを '1' にそろえる"""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    s = str(v).strip()
    try:
        return str(int(float(s)))
    except ValueError:
        return s


def read_zip_layers(path):
    """zip 内の .geojson（優先）または .shp をすべて読む"""
    layers = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    geojsons = [n for n in names if n.lower().endswith(".geojson")]
    shps = [n for n in names if n.lower().endswith(".shp")]
    targets = geojsons if geojsons else shps
    for name in targets:
        uri = f"zip://{path}!{name}"
        gdf = None
        for enc in (None, "cp932", "utf-8"):
            try:
                kw = {"encoding": enc} if (enc and name.lower().endswith(".shp")) else {}
                gdf = gpd.read_file(uri, **kw)
                break
            except Exception as e:  # noqa: BLE001
                err = e
        if gdf is None:
            print(f"  ! 読めませんでした: {name} ({err})")
            continue
        print(f"  - {os.path.basename(path)} / {name}: {len(gdf)} 件")
        layers.append(gdf)
    return layers


def read_raw(path):
    if path.lower().endswith(".zip"):
        return read_zip_layers(path)
    gdf = gpd.read_file(path)
    print(f"  - {os.path.basename(path)}: {len(gdf)} 件")
    return [gdf]


def kind_of(gdf):
    cols = " ".join(map(str, gdf.columns))
    if "A33_" in cols:
        return "dosha"
    if "W05_" in cols:
        return "river"
    if "N03_" in cols:
        return "boundary"
    return None


def clip(gdf):
    if gdf.crs is None:
        gdf = gdf.set_crs(6668)  # JGD2011 緯度経度
    gdf = gdf.to_crs(4326)
    area = box(*BBOX)
    gdf = gdf[gdf.intersects(area)].copy()
    return gdf


def save(gdf, name):
    os.makedirs(OUT, exist_ok=True)
    gj = os.path.join(OUT, f"{name}.geojson")
    fgb = os.path.join(OUT, f"{name}.fgb")
    for p in (gj, fgb):
        if os.path.exists(p):
            os.remove(p)
    gdf.to_file(gj, driver="GeoJSON")
    gdf.to_file(fgb, driver="FlatGeobuf")
    print(f"  => data/{name}.geojson, data/{name}.fgb ({len(gdf)} 件)")


def is_csv_only_zip(path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
    return bool(names) and all(n.lower().endswith((".csv", ".txt", ".pdf")) for n in names)


def read_csv_any(src, name=None):
    """UTF-8（BOM付き含む）/ Shift_JIS どちらの CSV でも読む"""
    for enc in ("utf-8-sig", "cp932"):
        try:
            if name:
                with zipfile.ZipFile(src) as z, z.open(name) as f:
                    return pd.read_csv(f, encoding=enc, dtype=str)
            return pd.read_csv(src, encoding=enc, dtype=str)
        except (UnicodeDecodeError, pd.errors.ParserError):
            continue
    return None


def read_shelters():
    """raw/ の CSV（zip 内も可）から、緯度・経度列のある避難場所データを探す"""
    frames = []
    for p in sorted(glob.glob(os.path.join(RAW, "*"))):
        srcs = []
        if p.lower().endswith(".csv"):
            srcs = [(p, None)]
        elif p.lower().endswith(".zip"):
            with zipfile.ZipFile(p) as z:
                srcs = [(p, n) for n in z.namelist() if n.lower().endswith(".csv")]
        for src, name in srcs:
            df = read_csv_any(src, name)
            if df is None:
                continue
            lat = next((c for c in df.columns if "緯度" in c), None)
            lon = next((c for c in df.columns if "経度" in c), None)
            if not (lat and lon):
                continue
            print(f"  - {os.path.basename(p)}{' / ' + name if name else ''}: {len(df)} 件（避難場所）")
            frames.append((df, lat, lon))
    if not frames:
        return None
    out = []
    for df, lat, lon in frames:
        name_col = next((c for c in df.columns if "名" in c), None)
        addr_col = next((c for c in df.columns if "住所" in c), None)
        dosha_col = next((c for c in df.columns if "崖崩れ" in c or "土石流" in c), None)
        g = gpd.GeoDataFrame(
            {
                "name": df[name_col] if name_col else "",
                "address": df[addr_col] if addr_col else "",
                # 「崖崩れ、土石流及び地滑り」に対応している避難場所か（1 や ◎ などが入る）
                "dosha_ok": df[dosha_col].fillna("").str.strip().ne("").values
                if dosha_col else False,
            },
            geometry=gpd.points_from_xy(pd.to_numeric(df[lon], errors="coerce"),
                                        pd.to_numeric(df[lat], errors="coerce")),
            crs=6668,
        )
        if dosha_col:
            g.loc[df[dosha_col].fillna("").str.strip().isin(["0", "-", "×"]).values, "dosha_ok"] = False
        out.append(g[g.geometry.notna() & ~g.geometry.is_empty])
    return gpd.GeoDataFrame(pd.concat(out, ignore_index=True), geometry="geometry", crs=6668)


def main():
    files = sorted(
        p for p in glob.glob(os.path.join(RAW, "*"))
        if p.lower().endswith((".zip", ".geojson", ".shp"))
        and not (p.lower().endswith(".zip") and is_csv_only_zip(p))
    )
    if not files:
        sys.exit("raw/ に国土数値情報の zip を置いてください。")

    groups = {"dosha": [], "river": [], "boundary": []}
    print("読み込み:")
    for f in files:
        for gdf in read_raw(f):
            k = kind_of(gdf)
            if k:
                groups[k].append(gdf)

    if not groups["dosha"]:
        sys.exit("土砂災害警戒区域 (A33) のデータが見つかりません。")

    print("変換:")
    # --- 土砂災害警戒区域 ---
    d = pd.concat([clip(g) for g in groups["dosha"]], ignore_index=True)
    d = gpd.GeoDataFrame(d, geometry="geometry", crs=4326)
    d = d[d.geom_type.isin(["Polygon", "MultiPolygon"])].copy()
    d["phenomenon"] = d["A33_001"].map(lambda v: PHENOMENON.get(norm_code(v), str(v)))
    d["zone"] = d["A33_002"].map(lambda v: ZONE.get(norm_code(v), str(v)))
    # 区域区分の値が文字列で入っている版にも対応
    d.loc[d["zone"].str.contains("特別", na=False), "zone"] = "土砂災害特別警戒区域"
    # 特別警戒区域を上に描くため、警戒区域→特別警戒区域の順に並べる
    d["_order"] = (d["zone"] == "土砂災害特別警戒区域").astype(int)
    d = d.sort_values("_order").drop(columns="_order")
    save(d, "dosha_yokoze")

    # --- 河川（任意） ---
    if groups["river"]:
        r = pd.concat([clip(g) for g in groups["river"]], ignore_index=True)
        r = gpd.GeoDataFrame(r, geometry="geometry", crs=4326)
        r = gpd.clip(r, box(*BBOX))
        r = r[r.geom_type.isin(["LineString", "MultiLineString"])].copy()
        name_col = next((c for c in r.columns if c == "W05_004"), None)
        r["name"] = r[name_col].fillna("") if name_col else ""
        save(r, "river_yokoze")

    # --- 横瀬町の境界（任意） ---
    if groups["boundary"]:
        b = pd.concat([clip(g) for g in groups["boundary"]], ignore_index=True)
        b = gpd.GeoDataFrame(b, geometry="geometry", crs=4326)
        if "N03_004" in b.columns:
            b = b[b["N03_004"] == "横瀬町"]
        if len(b):
            b = b.dissolve().reset_index(drop=True)[["geometry"]]
            b["name"] = "横瀬町"
            save(b, "boundary_yokoze")

    # --- 指定緊急避難場所（任意・国土地理院 CSV） ---
    shelter_stats = None
    s = read_shelters()
    if s is not None and not len(s):
        s = None
    if s is not None and len(s):
        s = clip(s)
        s["risk"] = "区域外"
        for label in ("土砂災害警戒区域", "土砂災害特別警戒区域"):  # 後の方が優先
            zone = d[d["zone"] == label][["geometry"]]
            hit = gpd.sjoin(s[["geometry"]], zone, predicate="within", how="inner").index.unique()
            s.loc[hit, "risk"] = label
        save(s, "shelter_yokoze")
        shelter_stats = {
            "total": int(len(s)),
            "by_risk": s["risk"].value_counts().to_dict(),
            "dosha_designated": int(s["dosha_ok"].sum()),
        }

    # --- 集計（地図の凡例・発表用） ---
    stats = {
        "total": int(len(d)),
        "by_phenomenon": d["phenomenon"].value_counts().to_dict(),
        "by_zone": d["zone"].value_counts().to_dict(),
        "cross": d.groupby(["phenomenon", "zone"]).size().reset_index(name="n").to_dict("records"),
        "shelters": shelter_stats,
    }
    if "A33_006" in d.columns:
        y = d[d["A33_006"].fillna("").str.contains("横瀬町")]
        areas = y.groupby("A33_004").agg(
            phenomenon=("phenomenon", "first"),
            has_red=("zone", lambda z: bool((z == "土砂災害特別警戒区域").any())),
        )
        stats["yokoze_town_areas"] = {
            "note": "区域番号（A33_004）ごとに数えた数。警戒区域と特別警戒区域が同じ区域番号で別々のポリゴンになっているため",
            "total": int(len(areas)),
            "by_phenomenon": areas["phenomenon"].value_counts().to_dict(),
            "with_red_zone": int(areas["has_red"].sum()),
        }
        stats["yokoze_town_only"] = {
            "note": "ポリゴンの件数",
            "total": int(len(y)),
            "by_phenomenon": y["phenomenon"].value_counts().to_dict(),
            "by_zone": y["zone"].value_counts().to_dict(),
        }
    if s is not None and len(s):
        stats["shelters_in_zone"] = s[s["risk"] != "区域外"][["name", "risk", "dosha_ok"]].to_dict("records")
    with open(os.path.join(OUT, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    print("集計:", json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
