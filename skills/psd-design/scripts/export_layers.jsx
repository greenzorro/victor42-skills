/**
 * PSD 拆图层：把指定图层（可嵌套在组里）导出为满幅透明 PNG。
 *
 * 参数走 params.json：
 *   { "src": "/path/in.psd", "tmpDir": "/tmp/xxx",
 *     "layers": [{"name": "Layer-A", "file": "layer-a.png"}],
 *     "all": false }
 *
 * 只往 tmpDir 写（调用方保证它是纯 ASCII 路径），由 Python 搬到目标目录：
 * PS 的 saveAs 遇到中文路径会报 Error 8800。
 *
 * 为什么必须走 Photoshop：psd_tools 渲染矢量形状图层时不认复合路径的「洞」，
 * 字形封闭区域（口、田、日）会被填实。只有 PS 自己渲染才是真值。
 */
#target photoshop

app.displayDialogs = DialogModes.NO;

var paramsPath = (typeof arguments !== "undefined" && arguments.length > 0)
    ? arguments[0] : "/tmp/psd_design_params.json";
var pFile = new File(paramsPath);
pFile.open("r");
pFile.encoding = "UTF8";
var params = eval("(" + pFile.read() + ")");
pFile.close();

var tmpDir = new Folder(params.tmpDir);
if (!tmpDir.exists) { throw new Error("临时目录不存在: " + params.tmpDir); }

var doc = app.open(new File(params.src));
var opts = new PNGSaveOptions();
opts.compression = 6;
opts.interlaced = false;

/** 深度优先找到图层，chain 里是从顶层到该图层的祖先链 */
function findPath(container, name, chain) {
    for (var i = 0; i < container.layers.length; i++) {
        var l = container.layers[i];
        if (l.name === name) { chain.push(l); return true; }
        if (l.typename === "LayerSet") {
            chain.push(l);
            if (findPath(l, name, chain)) { return true; }
            chain.pop();
        }
    }
    return false;
}

/** 只留这条链上的图层可见 */
function isolate(chain) {
    for (var i = 0; i < doc.layers.length; i++) {
        doc.layers[i].visible = (doc.layers[i] === chain[0]);
    }
    for (var k = 0; k < chain.length - 1; k++) {
        var parent = chain[k];
        for (var j = 0; j < parent.layers.length; j++) {
            parent.layers[j].visible = (parent.layers[j] === chain[k + 1]);
        }
    }
    chain[chain.length - 1].visible = true;
}

function safeName(s) {
    var nm = s.replace(/[:*?"<>|]/g, "_");
    return nm.split(String.fromCharCode(92)).join("_");
}

var rows = [];
var LAST_ERR = "";

/** 导出 chain 指向的图层，结果压进 rows（制表符分隔，给 Python 解析） */
function exportPath(chain, fileName, label) {
    isolate(chain);
    try {
        doc.saveAs(new File(tmpDir.fsName + "/" + fileName), opts, true, Extension.LOWERCASE);
    } catch (e) {
        LAST_ERR = e.message;
        rows.push(["MISS", "", label, LAST_ERR].join("\t"));
        return false;
    }
    rows.push(["OK", fileName, label, ""].join("\t"));
    return true;
}

if (params.all) {
    // 按索引遍历顶层图层：同名图层不会互相顶掉，文件名冲突自动加序号
    var used = {};
    for (var i = 0; i < doc.layers.length; i++) {
        var layer = doc.layers[i];
        var base = safeName(layer.name);
        var fileName = base + ".png";
        var n = 2;
        while (used[fileName.toLowerCase()]) {
            fileName = base + "-" + n + ".png";
            n++;
        }
        used[fileName.toLowerCase()] = true;
        exportPath([layer], fileName, layer.name);
    }
} else {
    for (var k = 0; k < params.layers.length; k++) {
        var spec = params.layers[k];
        var chain = [];
        if (!findPath(doc, spec.name, chain)) {
            rows.push(["MISS", "", spec.name, "找不到该图层"].join("\t"));
            continue;
        }
        exportPath(chain, spec.file, spec.name);
    }
}

doc.close(SaveOptions.DONOTSAVECHANGES);

var rf = new File(tmpDir.fsName + "/_result.tsv");
rf.encoding = "UTF8";
rf.open("w");
rf.write(rows.join("\n"));
rf.close();
