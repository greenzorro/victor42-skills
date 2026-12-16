"""PSD 拆图层 CLI 包装：写 params.json → 跑 export_layers.jsx → 结果搬回目标目录。

用法：
    python export_layers.py in.psd outdir --all
    python export_layers.py in.psd outdir --layer "Layer-A:layer-a.png" --layer "Layer-B:layer-b.png"

Photoshop 只往临时目录写（纯 ASCII 路径），落盘后由 Python 搬到 outdir：
PS 直接 saveAs 到带中文的目录会报 8800，绕开它比事后解释便宜。
"""
import argparse
import os
import shutil
import tempfile

import _ps

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT = "_report.txt"
RESULT = "_result.tsv"


def run_jsx(jsx_name, params, ps_app=None, timeout=600):
    return _ps.run_jsx_with_params(os.path.join(HERE, jsx_name), params,
                                   ps_app, timeout=timeout)


def export(src, outdir, all_layers=False, layers=None, ps_app=None):
    """返回 dict(copied, missed, report)：PNG 落到 outdir，核对表写 outdir/_report.txt。"""
    workdir = tempfile.mkdtemp(prefix="psd_export_")
    try:
        run_jsx("export_layers.jsx",
                {"src": os.path.abspath(src), "tmpDir": workdir,
                 "all": all_layers, "layers": layers or []}, ps_app)

        result_path = os.path.join(workdir, RESULT)
        if not os.path.exists(result_path):
            raise RuntimeError("导出未完成：Photoshop 可能被弹窗阻塞（没有 _result.tsv）")
        with open(result_path, encoding="utf-8") as fp:
            rows = [line.split("\t") for line in fp.read().splitlines() if line.strip()]

        os.makedirs(outdir, exist_ok=True)
        report, copied, missed = [], 0, 0
        for row in rows:
            status, fname, layer, err = (row + ["", "", "", ""])[:4]
            if status == "OK":
                shutil.copy(os.path.join(workdir, fname), os.path.join(outdir, fname))
                copied += 1
                report.append(f"OK   {layer} -> {fname}")
            else:
                missed += 1
                report.append((f"MISS {layer}  <- {err}").rstrip())

        report_path = os.path.join(outdir, REPORT)
        with open(report_path, "w", encoding="utf-8") as fp:
            fp.write("\n".join(report) + "\n")
        return dict(copied=copied, missed=missed, report=report_path)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("outdir")
    ap.add_argument("--all", action="store_true", help="导出全部顶层图层（同名自动加序号）")
    ap.add_argument("--layer", action="append", default=[], help="图层名:输出文件名")
    ap.add_argument("--ps", default=None, help="Photoshop 应用名，默认自动探测")
    a = ap.parse_args()

    layers = []
    for spec in a.layer:
        name, _, fname = spec.partition(":")
        layers.append({"name": name, "file": fname or (name + ".png")})

    r = export(a.src, a.outdir, a.all, layers, a.ps)
    print(f"{r['copied']} 个图层导出到 {a.outdir}，核对表 {r['report']}")
    raise SystemExit(1 if r["missed"] else 0)
