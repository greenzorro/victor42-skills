/**
 * 字体可用性探针：确认 Photoshop 真的认识某个 PostScript 字体名。
 *
 * PS 对字体名不做校验：写错/字体被隔离时会「静默回落」到别的字体
 * （macOS 上常见回落到 KozGoPr6N），导致 PSD 里字形不对却查不出原因。
 *
 * 用法：params.json 传 { "names": ["YourFont_55_Regular", ...], "out": "/tmp/fonts.txt" }
 * 输出：每行 "true|false \t 请求的名字 \t PS 实际解析到的名字"，两者不等即说明没装上。
 * 纯文本而非 JSON：ExtendScript 没有 JSON 对象。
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

var doc = app.documents.add(UnitValue(400, "px"), UnitValue(400, "px"), 72, "probe",
                            NewDocumentMode.RGB, DocumentFill.WHITE);
var rows = [];

for (var i = 0; i < params.names.length; i++) {
    var t = doc.artLayers.add();
    t.kind = LayerKind.TEXT;
    t.textItem.contents = "测 Aa 123";
    t.textItem.size = UnitValue(20, "pt");
    try { t.textItem.font = params.names[i]; } catch (e) {}
    var resolved = t.textItem.font;
    rows.push((resolved === params.names[i] ? "true" : "false") + "\t" + params.names[i] + "\t" + resolved);
}

doc.close(SaveOptions.DONOTSAVECHANGES);

var f = new File(params.out);
f.encoding = "UTF8";
f.open("w");
f.write(rows.join("\n"));
f.close();
