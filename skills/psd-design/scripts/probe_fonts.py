"""字体探针 CLI：确认 PS 是否真的认识这些 PostScript 字体名。

用法：
    python probe_fonts.py YourFont_55_Regular YourFont_95_ExtraBold
    python probe_fonts.py --ps "Adobe Photoshop 2026" YourFont_75_SemiBold
"""
import argparse
import os

import _ps

HERE = os.path.dirname(os.path.abspath(__file__))


def probe(names, ps_app=None):
    """返回 [(requested, resolved, ok)]；PS 不认识 requested 时，resolved 是它实际回落的字体。"""
    out = _ps.tmp_path("psd_design_fonts.txt")
    _ps.run_jsx_with_params(os.path.join(HERE, "probe_fonts.jsx"),
                            {"names": list(names), "out": out}, ps_app, timeout=300)
    rows = []
    with open(out, encoding="utf-8") as fp:
        for line in fp.read().splitlines():
            if not line.strip():
                continue
            ok, requested, resolved = (line.split("\t") + ["", "", ""])[:3]
            rows.append((requested, resolved, ok == "true"))
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="确认 Photoshop 是否认识这些 PostScript 字体名")
    ap.add_argument("names", nargs="+")
    ap.add_argument("--ps", default=None, help="Photoshop 应用名，默认自动探测")
    a = ap.parse_args()

    rows = probe(a.names, a.ps)
    if not rows:
        raise SystemExit("探针没有返回结果：看 Photoshop 是否被弹窗阻塞")

    bad = 0
    for requested, resolved, ok in rows:
        bad += 0 if ok else 1
        print(f"{'OK  ' if ok else '回落'} {requested}"
              + ("" if ok else f"  → 实际渲染为 {resolved}"))
    print(f"\n{len(rows)} 个字体，{bad} 个不可用")
    raise SystemExit(1 if bad else 0)
