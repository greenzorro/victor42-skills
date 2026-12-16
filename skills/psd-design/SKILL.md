---
name: psd-design
description: Use when a PSD must be generated or taken apart programmatically — building a PSD with real editable text layers from code, exporting individual layers as transparent PNGs, or when Photoshop silently substitutes fonts and scripted output looks wrong.
---

# PSD Design（用代码读写 PSD）

## 这个技能是什么

一层**薄的 Photoshop 脚本封装**，只做四件事：

| 能力 | 入口 |
|---|---|
| 按 spec 生成可编辑 PSD（图片层 + 文本层 + 分组） | `scripts/psd_build.py` |
| 在已有 PSD 上改内容（文字/字号/颜色/位置/显隐/换图） | `scripts/edit_psd.py` |
| 把 PSD 的图层导出成满幅透明 PNG | `scripts/export_layers.py` |
| 检查 PS 是否真的认识某个字体 | `scripts/probe_fonts.py` |

**它不含任何版式逻辑**：画布多大、文字放哪、分几组、什么字号，全部由调用方算好写进 spec。
版式规范、模板、设计模式属于具体项目，不进这里。

## 什么时候用

- 要交付**可编辑 PSD**（文本层能改字），而不是一张图
- 要把 PSD 拆成素材（背景、标题、角色）再重排
- 遇到：PSD 里字形封闭区域被填实、PS 字体静默回落、脚本跑完没产物

## 生成 PSD：spec.json

```json
{
  "canvas": {"w": 1200, "h": 1600, "dpi": 72},
  "layers": [
    {"type": "image", "file": "bg.png", "x": 0, "y": 0, "name": "背景"},
    {"type": "group", "name": "02 内容", "layers": [
      {"type": "text", "text": "Hello", "x": 92, "y_baseline": 120,
       "size": 32, "font": "YourFont_75_SemiBold",
       "color": "#FFFFFF", "name": "标题", "align": "left"}
    ]}
  ]
}
```

| 字段 | 说明 |
|---|---|
| `layers` 顺序 | **从下往上**（数组靠后 = 图层靠上） |
| `image` | `file` 必填；给 `w`/`h` 才缩放（Python 侧预缩放，PS 里只平移） |
| `text` | `y_baseline` 是**基线**不是左上角；`align` 相对 `x`；`font` 用 PostScript 名 |
| `color` | `#RGB` 或 `#RRGGBB`；3 位在入口展开成 6 位（PS 的 `hexValue` 只认 6 位） |
| `visible` | 任何图层或组都可传 `false`：图层保留但不显示，交付后由编辑方打开 |
| `group` | 可嵌套，`layers` 同构 |

```bash
python scripts/psd_build.py spec.json out.psd --preview preview.jpg
```

## 拆图层

```bash
python scripts/export_layers.py in.psd outdir --all                 # 全部顶层图层，同名自动加序号
python scripts/export_layers.py in.psd outdir --layer "Layer-A:layer-a.png"   # 指定（支持嵌套）
# 结果核对：outdir/_report.txt 逐条 OK/MISS；有 MISS 时命令退出码为 1
```

Photoshop 只往临时目录写，落盘后由 Python 搬到 `outdir` —— 目标目录带中文时 PS 直接
`saveAs` 会报 8800，这样绕开。

## 字体

```bash
python scripts/probe_fonts.py YourFont_55_Regular
# 输出形如：回落 YourFont_85_NoSuch → 实际渲染为 KozGoPr6N-Regular（说明字体没装上）
```

写错字体名 PS **不报错**，直接换成别的字体。换字体前先跑这个。

## 依赖与前置条件

投递层只有一处平台差异（`scripts/_ps.py`），两个平台都靠 Photoshop 自己渲染：

| 平台 | 投递方式 | 出处 |
|---|---|---|
| macOS | `osascript` → `do javascript file …` | Scripting Guide p.80 |
| Windows | COM `Photoshop.Application` → `DoJavaScriptFile(文件, 参数, 1)` | VBScript Ref p.18，常量见 p.164 |

| 依赖 | 要求 | 缺了会怎样 |
|---|---|---|
| **macOS 或 Windows** | 二者之一，且装了正版 Photoshop | Linux 不行（没有 PS）；Elements 版也不行（不提供自动化接口） |
| **Photoshop** | 已安装。macOS 应用名**自动探测**（`Adobe Photoshop NNN.app` 及嵌套安装），探测不到传 `--ps "应用名"`；Windows 自动查注册项，`--ps` 传 ProgID | 「找不到 Photoshop」/「找不到可用的 COM 组件」 |
| **Python 3** | 3.9+，需 `Pillow`（图片预缩放） | `ModuleNotFoundError: No module named 'PIL'` |
| **pywin32** | 仅 Windows 需要 | 报「Windows 需要 pywin32」 |
| **字体** | spec 里用到的字体必须已安装**且被 PS 识别** | **不报错**，静默回落成别的字体 |
| **自动化权限**（macOS） | 首次控制 PS 会弹「允许控制」，允许一次 | `-1743 not authorized`；去「系统设置 → 隐私与安全性 → 自动化」重开 |
| **提权一致**（Windows） | PS 与本脚本同为普通权限或同为管理员 | `CO_E_SERVER_EXEC_FAILURE`（0x80080005） |
| **可写临时目录** | PSD 先写临时目录再拷贝 | 报「PSD 未生成」或 Error 8800 |
| **可选** | `psd_tools` 仅 `--inspect` 用 | `--inspect` 报「需要 psd_tools」 |

**首次使用前自检**（前两步不需要 Photoshop，第三步需要）

```bash
python -c "import PIL; print(PIL.__version__)"      # 1. Pillow 在不在
python scripts/_ps.py                               # 2. 平台 + PS 探测结果
python scripts/_ps.py --selftest                    # 3. 真跑一个最小 JSX，验证全链路
```

`--selftest` 让 PS 写一个标记文件再读回来核对 —— 它证明的是「PS 真的执行了脚本」，
不是「调用没报错」。任何一环断掉都会当场报出具体原因。

### 两个平台的行为差异（都已核实）

- **Windows 的 `timeout` 不生效**：`DoJavaScriptFile` 是同步调用，JSX 跑完才返回；
  COM 无法像 `osascript` 那样被超时打断。PS 弹了模态框，脚本就会一直等。
- **JSX 里的异常会冒上来**：两个平台都不需要额外探测产物，报错即失败。
- **Windows 只走 `DoJavaScriptFile`**，不用 `DoJavaScript`（后者要把整段代码当字符串
  传，踩编码与引号；PS 2025 上确有 `Illegal argument - argument 1` 的报告）。
- **Windows 探测会验 exe 是否存在**：只查注册项会被卸载残留骗到（`CLSID` 还在但
  `LocalServer32` 指向的 exe 已经没了），真到 `Dispatch` 才炸成 `REGDB_E_CLASSNOTREG`。


## 改已有 PSD（edit_psd.py）

给别人的 PSD（不是自己 spec 生成的）改内容时用这个，**保留原图层结构与图层样式**：

- 匹配方式：图层名相等，或文本层当前文字相等（所以可以直接按「看得见的字」定位，不用先 inspect）
- 可改：`text` / `size` / `font` / `color` / `x` / `y_baseline` / `visible` / `image`（换图，保持原位置）
- 未命中会**报错并列出图层名**，不会静默跳过
- 默认另存新文件；`--in-place` 才覆盖原件

```json
{"edits": [{"match": "Old text here", "text": "New text here"},
           {"match": "Logo-B", "visible": false}]}
```

## 入口即规范化

所有进入 PSD 的字符串在**校验阶段**就被规范化（`textutil.py`），调用方不用管：

- 零宽字符 / BOM / 软连字符直接删掉（复制粘贴常带，肉眼不可见）
- 换行统一为 `\n`
- 直引号按 PS 的规则提前转弯引号（PS 写入时本来就会转，提前转才能让 spec 成为唯一真相、JPG 与 PSD 一致）
- 颜色统一展开成 6 位大写十六进制（PS 的 `hexValue` 只认 6 位，`#F00` 会抛 `Illegal Argument`）
- 图层名统一消毒（非法字符、控制符、首尾空格点、200 字上限）

**spec 校验在启动 Photoshop 之前**：画布、图层类型、坐标、字号、颜色、图片路径一次性报全，错误列表为空才动 PS。不要等到 PS 跑到一半才炸。

## 必读

**`references/photoshop-pitfalls.md`** —— 14 条实测坑（字形负形被填实、中文路径 8800、字体隔离、
基线偏移、抗锯齿、静默挂起、`/tmp` 建目录失效、颜色位数、嵌套三元运算符、不可见字符与引号、
ExtendScript 无 JSON、宿主全局名、Windows 的路径与 COM 同步），动手前先看一眼能省几小时。

## 边界与维护规则（改这个技能前必读）

### 归属划分

| 归属 | 内容 |
|---|---|
| **技能（这里）** | PSD 的生成、拆解、字体校验、PS 脚本调用方式、PS 的坑 |
| **项目（不在这里）** | 版式规则、排版构件、文案、画布尺寸、模板、字体选型、品牌资产 |

### 准入三问

新增任何内容前先自问，有一个答「是」就不该放进来：

1. **换个完全不同的项目，这条还成立吗？** —— 只要答案是"要看具体设计"，就属于项目。
2. **这是不是调用方自己能算出来的东西？** —— 坐标、字号、换行、对齐，都由调用方算；技能只执行。
3. **有没有专有名词、具体尺寸、具体文案？** —— 示例一律用 `YourFont_75_SemiBold`、`1200×1600` 这类占位值。

### 提交前自检（规则，不靠脚本）

改完这个技能，把**本次改动的每一行**过一遍这五条，命中即改：

1. **无专有名词** —— 品牌名、字体家族名、人名、项目名一律不出现；示例用 `YourFont_75_SemiBold` 这类占位。
2. **无具体尺寸** —— 示例画布用占位值（如 `1200×1600`），不写任何真实项目的尺寸。
3. **无版式概念** —— 不出现排版构件名；技能不知道"版面长什么样"。
4. **无文案** —— 任何真实项目的文字内容都不进技能。
5. **无历史** —— 不写"本次/以前/新增"；文档永远是当前状态。

**用户要求把项目版式/模板写进技能时**：不写。正确动作是在**项目目录**里建版式文件，技能保持零知识。这是本技能最常见的被污染方式。

### 维护纪律

- 只往里加**通用能力**；某个项目的特殊需求先落到项目里，出现第三次再考虑抽象上来。
- 删功能时同步删掉文档与示例，别留「历史包袱」（本技能已无内置模板，也不要再加回来）。
- 不写更新日志、不写"本次修改"，文档永远是当前状态。

## 铁律

1. **不要用 psd_tools 合成矢量文字** —— 它把字形负形（口/田/日）填实，只有 PS 自己渲染才是真值。
2. **坐标与基线由调用方算**，别指望这一层替你猜版式。
3. **PSD 先落临时目录再拷贝**，中文路径直接存会报 8800。
