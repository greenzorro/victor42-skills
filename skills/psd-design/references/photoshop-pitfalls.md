# Photoshop 脚本的 14 个坑

都是实测踩过的，按出现频率排。

## 1. psd_tools 合成矢量图层会填掉字形负形

`psd_tools` 的 `composite()` 渲染 shape 图层时不认复合路径的洞：「播」的田、「商」的口会被填成实心块。
1× 缩略图看不出来，放大 2× 才发现。

**解法**：拆素材一律走 Photoshop 自己渲染（`export_layers.jsx`：逐图层只留自己可见 → `saveAs(PNG)`）。
**验证**：把拆出的图层按原坐标重新叠回整图，与 PS 导出的同名 JPG 逐像素比，平均差 <3/255 才算过。

## 2. 存中文/特殊字符路径报 Error 8800

`doc.saveAs(new File("/some/中文目录/x.psd"))` 会抛 `Error 8800: General Photoshop error`，但没有任何有用信息。

**解法**：先存 `/tmp/xxx.psd`，再用 Python `shutil.copy` 到目标路径。`build_psd.py` 已内置。

## 3. 字体被 macOS 隔离 → PS 里根本不存在 → 静默回落

`~/Library/Fonts` 里有 TTF 文件、`fc-list` 也能看到，但 PS 的 `app.fonts` 里没有。
此时设 `textItem.font = "..."` **不报错**，PS 会回落到别的字体（实测回落到 `KozGoPr6N`），PSD 里字形就错了。

**排查**：
```bash
xattr -l ~/Library/Fonts/SomeFont.ttf     # 看有没有 com.apple.quarantine
xattr -d com.apple.quarantine ~/Library/Fonts/*.ttf
```
然后**重启 Photoshop**（字体在启动时加载），再跑 `probe_fonts.py` 确认。

## 4. PostScript 名 ≠ 文件名

例：某家族文件名是 `Family-2-85-Bold.ttf`，PS 里认的名字却是 `Family_2_85_Bold`（下划线、去掉连字符）。同一个字体两套名字是常态。
写错不报错，直接回落。

**取真名**：
```python
from fontTools.ttLib import TTFont
t = TTFont(path)
print([r.toUnicode() for r in t["name"].names if r.nameID == 6])
```
或者 `probe_fonts.py` 反查。

## 5. 文本 position 是「基线」，不是「左上角」

设计稿坐标（PIL 的 `anchor="la"` 是顶部）转 PS 时必须补偏移：
- 顶部对齐：`y_ps = y_top + 0.80 * size`
- 垂直居中（文字框内居中）：`y_ps = y_center + 0.36 * size`
- 居中对齐：还要把 x 换成 `x_center - 文本宽度/2`

不补的话整块文字会整体偏下约 0.8 行，肉眼像「没对齐」。

## 6. AntiAlias.SHARP 让小字发虚带暗边

`ti.antiAliasMethod = AntiAlias.SHARP` 在深色/彩色底上会让 20px 左右的字出现一圈暗边，看起来像投影。
另外从别的文档继承来的图层样式也会干扰。

**解法**：`AntiAlias.SMOOTH` + `try { layer.clearLayerStyle(); } catch(e) {}`。

## 7. AppleScript 调用会「静默挂起」

`osascript -e 'tell application "Adobe Photoshop 2026" to do javascript file "..."'` 若 PS 弹了任何对话框（缺字体、色彩配置不匹配、存盘确认），调用会一直挂着不返回，看起来像卡死。

**解法**：
- JSX 开头 `app.displayDialogs = DialogModes.NO;`
- 用 `subprocess.run(..., timeout=180)` 兜住
- 生成的产物不存在就直接报错，不要无限等
- 调试期可以先 `pkill -9 -f "Adobe Photoshop"` 重来

## 8. `Folder.create()` 在 `/tmp` 下失效

ExtendScript 里 `new Folder("/tmp/x").create()` 返回 false 且不报错（macOS 的 `/tmp` 是指向 `/private/tmp` 的软链）。
结果就是：目录不存在 → `saveAs` 抛 8800 → 如果外面还包了 try/catch，就变成「静默什么都没生成」。

**解法**：输出目录一律在 Python 侧 `os.makedirs(..., exist_ok=True)` 建好再调 JSX；JSX 里只做存在性断言。

## 9. ExtendScript 的嵌套三元运算符按左结合解析

`(cond1 ? A : cond2) ? B : C` 里外层 `?:` 先结合：`cond1` 为真时第一段求值为枚举 `A`（truthy），第二段直接落到 `B`，**永远拿不到你以为的值**。
不报错，症状是「值看起来对但差一档」（如对齐枚举 CENTER 存成了 RIGHT），极难排查。

**解法**：多分支枚举选择一律写 `if/else`；单层三元运算符不受影响。

## 10. 不可见字符与引号形态：JPG 与 PSD 不一致的隐形来源

复制来的文案常带 BOM / 零宽空格 / 软连字符；英文直引号在 PS 写入文本层时会被转成弯引号，而 PIL 不会。
两者叠加的结果是：JPG 和 PSD 看起来「差不多」，逐字比对才发现差一个字符。

**解法**：所有文本在入口统一规范化（删不可见字符、统一换行、按 PS 规则预转引号），让 spec 成为唯一真相。见 `textutil.normalize_text`。

## 11. ExtendScript 里没有 `JSON` 对象

`JSON.stringify` 直接报 `JSON is undefined`。要把结果回传给调用方，只能手工拼字符串或逐行写文本。

**解法**：回传文件用「首行数字 + 后续每行一条」的纯文本协议，Python 侧按行解析；不要指望在 JSX 里序列化对象。

## 12. Windows：`/tmp` 不存在，COM 调用也打不断

三件在 Windows 上会让人白查半天的事：

- **`/tmp` 不是 `/tmp`**。Python 里写 `/tmp/x.json` 会落到当前盘的 `C:\tmp\x.json`，多半没这个目录。跨平台临时文件一律走 `_ps.tmp_path(name)`；JSX 侧用 `arguments[0]` 收路径（`export_layers.jsx` / `probe_fonts.jsx` 已内置）。
- **`DoJavaScriptFile` 同步且不可中断**。它等 JSX 跑完才返回，PS 弹模态框就一起卡住；`timeout` 只在 macOS 生效，别以为设了就有保险。
- **注册项存在 ≠ 装了 PS**。卸载残留的 `HKCR\Photoshop.Application\CLSID` 会让探测误报，真到 `Dispatch` 才变成 `REGDB_E_CLASSNOTREG`。所以探测还要验 `LocalServer32` 指向的 exe 是否存在。

**解法**：先用 `python scripts/_ps.py --selftest` 打通链路，再谈设计。

## 13. 颜色只认 6 位十六进制

`SolidColor().rgb.hexValue = "F00"` 抛 `Illegal Argument`，`"FF0000"` 正常。
设计侧的 `#F00` 缩写很常见，直接透传会在 PS 阶段炸——而校验若放行 `#RGB`，
就变成「校验说没事、PS 说 Illegal Argument」。

**解法**：入口把 3 位展开成 6 位大写（`textutil.normalize_color`），JSX 里只写值。

## 14. 顶层 `var path = []` 无效：宿主全局变量覆盖不掉

ExtendScript 的全局对象上预置了 `path`（当前应用所在目录，Folder 类型）和 `app`。
在脚本顶层写 `var path = []`，声明被静默忽略，`path` 仍是那个 Folder，于是
`path.push(...)` 报 `path.push is not a function`。同样的语句写在函数内部则正常。

**解法**：顶层变量避开宿主全局名（`path`、`app`…），祖先链之类的变量换个名字（如 `chain`）；
函数参数同名不受影响。

## 附：一句话排查表

| 症状 | 先查 |
|---|---|
| 字形被填实 | 是不是用 psd_tools 合的图 → 改用 PS 导出 |
| 字全变成另一种字体 | `probe_fonts.py` + `xattr -l` |
| PSD 存不出来 | 路径是不是中文 → 先存 /tmp |
| 文字整体偏下 | 基线补偿 0.80em 加了没 |
| 小字有暗边 | `AntiAlias.SHARP` → 改 `SMOOTH` |
| 脚本卡住不动 | PS 有弹窗；`pkill` 后重跑 |
| 脚本跑完但没产物 | 输出目录没建成（见坑 8）；先 `os.makedirs` |
| 颜色报 `Illegal Argument` | 是不是 3 位缩写（见坑 13）→ 入口展开 |
| `path.push is not a function` | 顶层变量撞了宿主全局名（见坑 14）→ 改名 |
| Windows 报「找不到可用的 COM 组件」 | PS 没装 / Elements 版 / 卸载残项；跑 `_ps.py` |
| Windows 报 `CO_E_SERVER_EXEC_FAILURE` | PS 与脚本提权级别不一致 |
| JPG 和 PSD 对不上 | 两边是不是用了不同的坐标来源 |
| 枚举值「差一档」（对齐/混合模式等） | 是不是嵌套三元运算符（见坑 9）→ 改 `if/else` |
| JPG 与 PSD 差一个字符 | 不可见字符或引号形态（见坑 10）→ 入口规范化 |
| JSX 报 `JSON is undefined` | ExtendScript 无 JSON（见坑 11）→ 纯文本回传 |
