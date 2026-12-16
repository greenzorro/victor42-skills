"""在已有 PSD 上原地修改内容（不改结构）。

匹配方式：图层名相等，或文本层当前文字相等（递归进组；多处命中则全部应用），支持：
  text        替换文本内容（自动做入口规范化）
  size/font/color/x/y_baseline   改文本属性（y_baseline 是基线）
  visible     显示/隐藏
  image       用新图替换该图层像素（保持原位置与堆叠顺序）

默认**另存为新文件**，不碰原件；--in-place 才覆盖。

用法：
    python edit_psd.py in.psd edits.json out.psd
    python edit_psd.py in.psd edits.json --in-place

edits.json:
{
  "edits": [
    {"match": "Old text here", "text": "New text here"},
    {"match": "Logo-B", "visible": false},
    {"match": "Background", "image": "new_bg.png"},
    {"match": "Title", "size": 40, "y_baseline": 200}
  ]
}
"""
import argparse
import json
import os
import shutil
import tempfile
import time

import _ps
import textutil

TMP_PSD = "out.psd"
TMP_RESULT = "result.json"


def _jsx(src, edits, workdir, out_path):
    parts = [f"""#target photoshop
app.displayDialogs = DialogModes.NO;
try {{ app.preferences.useSmartQuotes = false; }} catch (e) {{}}
var doc = app.open(new File({json.dumps(src)}));
var edits = {json.dumps(edits, ensure_ascii=False)};
var missing = [];
var applied = 0;

// 匹配规则：图层名相等，或（文本层）当前文字内容相等 —— 这样可以直接按「看得见的字」定位
function findLayers(container, name, out) {{
    for (var i = 0; i < container.layers.length; i++) {{
        var l = container.layers[i];
        var hit = (l.name === name);
        if (!hit && l.kind === LayerKind.TEXT) {{
            try {{ hit = (l.textItem.contents === name); }} catch (e) {{}}
        }}
        if (hit) {{ out.push(l); }}
        if (l.typename === "LayerSet") {{ findLayers(l, name, out); }}
    }}
    return out;
}}

for (var e = 0; e < edits.length; e++) {{
    var ed = edits[e];
    var found = findLayers(doc, ed.match, []);
    if (found.length === 0) {{ missing.push(ed.match); continue; }}
    for (var k = 0; k < found.length; k++) {{
        var l = found[k];
        if (ed.visible !== undefined) {{ l.visible = ed.visible; }}
        var isText = (l.kind === LayerKind.TEXT);
        if (ed.text !== undefined || ed.size !== undefined || ed.font !== undefined ||
            ed.color !== undefined || ed.x !== undefined || ed.y_baseline !== undefined) {{
            if (!isText) {{ missing.push(ed.match + "（不是文本层）"); continue; }}
            var ti = l.textItem;
            if (ed.text !== undefined) {{ ti.contents = ed.text; }}
            if (ed.size !== undefined) {{ ti.size = UnitValue(ed.size, "pt"); }}
            if (ed.font !== undefined) {{ ti.font = ed.font; }}
            if (ed.color !== undefined) {{
                var c = new SolidColor();
                c.rgb.hexValue = ed.color;
                ti.color = c;
            }}
            if (ed.x !== undefined || ed.y_baseline !== undefined) {{
                var p = ti.position;
                var nx = (ed.x !== undefined) ? ed.x : p[0].value;
                var ny = (ed.y_baseline !== undefined) ? ed.y_baseline : p[1].value;
                ti.position = [UnitValue(nx, "px"), UnitValue(ny, "px")];
            }}
        }}
        if (ed.image !== undefined) {{
            var b = l.bounds;
            var x0 = b[0].value, y0 = b[1].value;
            var d2 = app.open(new File(ed.image));
            var nl = d2.activeLayer.duplicate(doc, ElementPlacement.PLACEATBEGINNING);
            d2.close(SaveOptions.DONOTSAVECHANGES);
            app.activeDocument = doc;
            doc.activeLayer = nl;
            nl.move(l, ElementPlacement.PLACEBEFORE);
            var nb = nl.bounds;
            nl.translate(UnitValue(x0 - nb[0].value, "px"), UnitValue(y0 - nb[1].value, "px"));
            nl.name = l.name;
            l.remove();
        }}
        applied++;
    }}
}}

var opts = new PhotoshopSaveOptions(); opts.layers = true; opts.embedColorProfile = true;
doc.saveAs(new File({json.dumps(os.path.join(workdir, TMP_PSD))}), opts, false, Extension.LOWERCASE);
doc.close(SaveOptions.DONOTSAVECHANGES);

// ExtendScript 没有 JSON 对象：写成纯文本（首行 applied，后续每行一个未命中图层名）
var rf = new File({json.dumps(os.path.join(workdir, TMP_RESULT))});
rf.encoding = "UTF8"; rf.open("w");
rf.writeln(String(applied));
for (var m = 0; m < missing.length; m++) {{ rf.writeln(missing[m]); }}
rf.close();
"""]
    return "\n".join(parts)


def edit(psd_path, edits, out_path=None, in_place=False, ps_app=None):
    if not out_path and not in_place:
        raise ValueError("必须给 out_path 或 --in-place（默认不碰原件）")
    target = os.path.abspath(psd_path if in_place else out_path)

    # 入口规范化：文本走统一规则，颜色展开成 PS 认的 6 位
    norm = []
    for ed in edits:
        ed = dict(ed)
        if "text" in ed:
            ed["text"] = textutil.normalize_text(ed["text"])
        if "color" in ed:
            if not textutil.is_color(ed["color"]):
                raise ValueError(f"color 必须是 #RGB 或 #RRGGBB，实际 {ed['color']!r}（match={ed.get('match')!r}）")
            ed["color"] = textutil.normalize_color(ed["color"])
        if "image" in ed and not os.path.isabs(ed["image"]):
            ed["image"] = os.path.abspath(ed["image"])
        norm.append(ed)

    workdir = tempfile.mkdtemp(prefix="psd_edit_")
    jsx_path = os.path.join(workdir, "edit.jsx")
    with open(jsx_path, "w", encoding="utf-8") as fp:
        fp.write(_jsx(os.path.abspath(psd_path), norm, workdir, target))
    _ps.run_jsx(jsx_path, ps_app, timeout=300, hint="检查 PSD 是否被 PS 占用/有弹窗")

    res_path = os.path.join(workdir, TMP_RESULT)
    tmp_psd = os.path.join(workdir, TMP_PSD)
    for _ in range(30):
        if os.path.exists(res_path):
            break
        time.sleep(1)
    if not os.path.exists(tmp_psd):
        raise RuntimeError("编辑未完成：Photoshop 可能被弹窗阻塞")

    with open(res_path, encoding="utf-8") as fp:
        lines = [l.strip() for l in fp.read().splitlines() if l.strip()]
    applied = int(lines[0]) if lines else 0
    missing = lines[1:] if len(lines) > 1 else []
    if missing:
        raise RuntimeError("以下图层未命中或未应用：\n  - " + "\n  - ".join(missing))

    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    shutil.copy(tmp_psd, target)
    shutil.rmtree(workdir, ignore_errors=True)
    return dict(path=target, applied=applied)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="在已有 PSD 上原地修改内容")
    ap.add_argument("psd")
    ap.add_argument("edits")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--in-place", action="store_true")
    ap.add_argument("--ps", default=None)
    a = ap.parse_args()
    with open(a.edits, encoding="utf-8") as fp:
        spec = json.load(fp)
    r = edit(a.psd, spec["edits"], a.out, a.in_place, a.ps)
    textutil.safe_print(f"已应用 {r['applied']} 处修改 → {r['path']}")
