"""通用 PSD 生成器：一份 spec.json → 可编辑 PSD（图层 + 文本层）+ 预览图。

这个脚本只做「把图层放上去」这一件事，不含任何版式逻辑：
坐标、字号、基线全部由调用方算好，这里只忠实执行。

spec.json:
{
  "canvas": {"w": 1200, "h": 1600, "dpi": 72},
  "layers": [                       // 数组顺序 = 从下往上
    {"type": "image", "file": "bg.png", "x": 0, "y": 0, "name": "背景"},
    {"type": "image", "file": "logo.png", "x": 40, "y": 30, "w": 120, "name": "LOGO"},
    {"type": "text", "text": "Hello", "x": 92, "y_baseline": 120,
     "size": 32, "font": "YourFont_75_SemiBold", "color": "#FFFFFF",
     "name": "标题", "align": "left", "visible": true},
    {"type": "group", "name": "02 内容", "layers": [ ... ]}
  ]
}

- image: file 必填；给 w/h 才缩放（等比拉伸到该尺寸）
- text : y_baseline 是**基线**，不是左上角；align: left|center|right（相对 x）
- 任意图层: visible 传 false 则保留图层但不显示（交付时留待编辑）
- group: 可嵌套，layers 同上

为什么必须走 Photoshop：见 references/photoshop-pitfalls.md（psd_tools 会填掉字形负形）。
"""
import argparse
import json
import os
import shutil
import tempfile
import time

from PIL import Image

import _ps
import textutil

TMP_PSD = "out.psd"
TMP_PREVIEW = "preview.jpg"


def _px(v):
    return f'UnitValue({v},"px")'


def _jsx(spec, workdir):
    W = spec["canvas"]["w"]
    H = spec["canvas"]["h"]
    dpi = spec["canvas"].get("dpi", 72)

    parts = [f"""#target photoshop
app.displayDialogs = DialogModes.NO;
try {{ app.preferences.useSmartQuotes = false; }} catch (e) {{}}
var doc = app.documents.add({_px(W)}, {_px(H)}, {dpi}, "psd", NewDocumentMode.RGB, DocumentFill.TRANSPARENT);

function placePng(path, x, y, name) {{
    var d = app.open(new File(path));
    var l = d.activeLayer.duplicate(doc, ElementPlacement.PLACEATBEGINNING);
    d.close(SaveOptions.DONOTSAVECHANGES);
    app.activeDocument = doc;
    doc.activeLayer = l;
    l.name = name;
    l.translate(UnitValue(x,"px"), UnitValue(y,"px"));
    return l;
}}

function addText(o) {{
    var l = doc.artLayers.add();
    l.kind = LayerKind.TEXT;
    var ti = l.textItem;
    ti.contents = o.text;
    ti.size = UnitValue(o.size, "pt");
    ti.font = o.font;
    var j;
    if (o.align === "center") {{ j = Justification.CENTER; }}
    else if (o.align === "right") {{ j = Justification.RIGHT; }}
    else {{ j = Justification.LEFT; }}
    ti.justification = j;
    ti.antiAliasMethod = AntiAlias.SMOOTH;
    var c = new SolidColor();
    c.rgb.hexValue = o.color;
    ti.color = c;
    ti.position = [UnitValue(o.x, "px"), UnitValue(o.y_baseline, "px")];
    try {{ l.clearLayerStyle(); }} catch (e) {{}}
    l.name = o.name || o.text.substring(0, 20);
    return l;
}}
"""]

    counter = {"n": 0}

    def emit(layers, container="doc", indent=""):
        for lay in layers:
            if lay.get("type") == "group":
                gvar = f"g{counter['n']}"
                counter["n"] += 1
                parts.append(f'{indent}var {gvar} = doc.layerSets.add(); {gvar}.name = {json.dumps(lay["name"], ensure_ascii=False)};')
                emit(lay.get("layers", []), gvar, indent)
                parts.append(f'{indent}{gvar}.move({container}, ElementPlacement.INSIDE);')
                if lay.get("visible") is False:
                    parts.append(f'{indent}{gvar}.visible = false;')
                continue

            var = f"l{counter['n']}"
            counter["n"] += 1
            if lay["type"] == "image":
                path = lay["file"]
                parts.append(f'{indent}var {var} = placePng({json.dumps(path, ensure_ascii=False)}, {lay.get("x",0)}, {lay.get("y",0)}, {json.dumps(lay.get("name","图层"), ensure_ascii=False)});')
                parts.append(f'{indent}{var}.move({container}, ElementPlacement.INSIDE);')
            else:
                o = {k: lay.get(k) for k in ("text", "x", "y_baseline", "size", "font", "color", "name", "align")}
                o["color"] = o.get("color") or "#FFFFFF"
                o["align"] = o.get("align") or "left"
                o["name"] = o.get("name") or ""
                parts.append(f'{indent}var {var} = addText({json.dumps(o, ensure_ascii=False)});')
                parts.append(f'{indent}{var}.move({container}, ElementPlacement.INSIDE);')
            if lay.get("visible") is False:
                parts.append(f'{indent}{var}.visible = false;')

    emit(spec["layers"])

    parts.append(f"""
for (var i = doc.layers.length - 1; i >= 0; i--) {{
    var l = doc.layers[i];
    if (l.typename === "ArtLayer" && l.kind === LayerKind.NORMAL && l.name === "Layer 1") {{ l.remove(); }}
}}
var opts = new PhotoshopSaveOptions(); opts.layers = true; opts.embedColorProfile = true;
doc.saveAs(new File({json.dumps(os.path.join(workdir, TMP_PSD))}), opts, false, Extension.LOWERCASE);
var jo = new JPEGSaveOptions(); jo.quality = 11;
doc.saveAs(new File({json.dumps(os.path.join(workdir, TMP_PREVIEW))}), jo, true, Extension.LOWERCASE);
""")
    return "\n".join(parts)


def validate_spec(spec):
    """启动 PS 之前把 spec 的问题一次性报全。返回错误列表（空 = 通过）。"""
    errs = []
    c = spec.get("canvas") or {}
    if not (isinstance(c.get("w"), int) and c["w"] > 0 and isinstance(c.get("h"), int) and c["h"] > 0):
        errs.append("canvas.w / canvas.h 必须是正整数")

    def walk(layers, path="layers"):
        if not isinstance(layers, list):
            errs.append(f"{path} 必须是数组")
            return
        for i, lay in enumerate(layers):
            where = f"{path}[{i}]"
            t = lay.get("type")
            if t not in ("image", "text", "group"):
                errs.append(f"{where}: type 必须是 image/text/group，实际 {t!r}")
                continue
            if "visible" in lay and not isinstance(lay["visible"], bool):
                errs.append(f"{where}: visible 必须是 true/false，实际 {lay['visible']!r}")
            if t == "group":
                walk(lay.get("layers", []), where + ".layers")
                continue
            name = textutil.sanitize_name(lay.get("name"))
            lay["name"] = name
            if t == "image":
                f = lay.get("file")
                if not f or not os.path.exists(f):
                    errs.append(f"{where}（{name}）: 图片不存在 -> {f}")
                for k in ("x", "y"):
                    if not isinstance(lay.get(k, 0), (int, float)):
                        errs.append(f"{where}（{name}）: {k} 必须是数字")
            else:
                if not isinstance(lay.get("text"), str) or lay["text"] == "":
                    errs.append(f"{where}（{name}）: text 必须是非空字符串")
                lay["text"] = textutil.normalize_text(lay["text"])
                for k in ("x", "y_baseline", "size"):
                    if not isinstance(lay.get(k), (int, float)):
                        errs.append(f"{where}（{name}）: {k} 必须是数字，实际 {lay.get(k)!r}")
                if not isinstance(lay.get("font"), str) or not lay.get("font"):
                    errs.append(f"{where}（{name}）: font 必须是 PostScript 名字符串")
                col = lay.get("color", "#FFFFFF")
                if not textutil.is_color(col):
                    errs.append(f"{where}（{name}）: color 必须是 #RGB 或 #RRGGBB，实际 {col!r}")
                else:
                    lay["color"] = textutil.normalize_color(col)
    walk(spec.get("layers"))
    return errs


def _prep_images(spec, workdir):
    """图片层按目标尺寸预缩放，PS 里只做平移（避免 PS 缩放带来的重采样差异）。"""
    n = 0
    def walk(layers):
        nonlocal n
        for lay in layers:
            if lay.get("type") == "group":
                walk(lay.get("layers", []))
            elif lay.get("type") == "image":
                src = lay["file"]
                if lay.get("w") and lay.get("h"):
                    im = Image.open(src).convert("RGBA").resize((int(lay["w"]), int(lay["h"])), Image.LANCZOS)
                    dst = os.path.join(workdir, f"img_{n}.png")
                    im.save(dst)
                    lay["file"] = dst
                n += 1
    walk(spec["layers"])
    return spec


def build(spec_path, out_psd, ps_app=None, preview=None, keep_tmp=False):
    with open(spec_path, encoding="utf-8") as fp:
        spec = json.load(fp)
    base_dir = os.path.dirname(os.path.abspath(spec_path))

    def resolve(layers):
        for lay in layers:
            if lay.get("type") == "group":
                resolve(lay.get("layers", []))
            elif lay.get("type") == "image" and not os.path.isabs(lay["file"]):
                lay["file"] = os.path.normpath(os.path.join(base_dir, lay["file"]))
    resolve(spec["layers"])

    errs = validate_spec(spec)
    if errs:
        raise RuntimeError("spec 校验失败（未启动 Photoshop）：\n  - " + "\n  - ".join(errs))

    workdir = tempfile.mkdtemp(prefix="psd_build_")
    spec = _prep_images(spec, workdir)
    jsx_path = os.path.join(workdir, "build.jsx")
    with open(jsx_path, "w", encoding="utf-8") as fp:
        fp.write(_jsx(spec, workdir))

    _ps.run_jsx(jsx_path, ps_app, timeout=180)

    tmp_psd = os.path.join(workdir, TMP_PSD)
    for _ in range(30):
        if os.path.exists(tmp_psd):
            break
        time.sleep(1)
    if not os.path.exists(tmp_psd):
        raise RuntimeError("PSD 未生成：Photoshop 可能被弹窗阻塞")

    os.makedirs(os.path.dirname(os.path.abspath(out_psd)) or ".", exist_ok=True)
    shutil.copy(tmp_psd, out_psd)
    if preview:
        shutil.copy(os.path.join(workdir, TMP_PREVIEW), preview)
    if not keep_tmp:
        shutil.rmtree(workdir, ignore_errors=True)
    return out_psd


def inspect(psd_path):
    """打印 PSD 的组/图层/文本内容，用于交付前核对。需要 psd_tools（可选依赖）。"""
    try:
        from psd_tools import PSDImage
    except ImportError:
        raise SystemExit("inspect 需要 psd_tools：pip install psd-tools")
    psd = PSDImage.open(psd_path)
    print(f"{psd_path}  {psd.size[0]}x{psd.size[1]}")

    def walk(layers, depth=0):
        for l in layers:
            pad = "  " * depth
            if l.is_group():
                print(f"{pad}[组] {l.name}")
                walk(l, depth + 1)
            elif l.kind == "type":
                print(f"{pad}文本 {l.name}: {l.text!r}")
            else:
                print(f"{pad}图层 {l.name} {tuple(int(v) for v in l.bbox)}")
    walk(psd)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="spec.json → 可编辑 PSD + 预览")
    ap.add_argument("spec", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--inspect", metavar="PSD", help="只查看 PSD 结构，不生成")
    ap.add_argument("--ps", default=None, help="Photoshop 应用名，默认自动探测")
    ap.add_argument("--preview", default=None)
    a = ap.parse_args()
    if a.inspect:
        inspect(a.inspect)
    else:
        if not a.spec or not a.out:
            ap.error("需要 spec 与 out 两个位置参数")
        print(build(a.spec, a.out, a.ps, a.preview))
