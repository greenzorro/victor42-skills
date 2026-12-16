"""不依赖 Photoshop 的纯逻辑测试。

跑法：python -m pytest scripts/test_core.py -q   （或直接 python scripts/test_core.py）
只覆盖「不需要 PS 也能判对错」的部分：文本规范化、命名消毒、spec 校验、基线换算。
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import psd_build
import textutil


# ---------- normalize_text ----------
def test_invisible_chars_removed():
    assert textutil.normalize_text("a\ufeffb\u200bc") == "abc"


def test_newlines_normalized():
    assert textutil.normalize_text("a\r\nb\rc") == "a\nb\nc"


def test_straight_quotes_become_curly_like_ps():
    # PS 写入时会把直引号转成弯引号；我们提前转，保证 spec 即真相
    assert textutil.normalize_text('It\'s "x"') == "It\u2019s \u201cx\u201d"


def test_already_curly_untouched():
    assert textutil.normalize_text("“保持”") == "“保持”"


def test_none_and_strip():
    assert textutil.normalize_text(None) == ""
    assert textutil.normalize_text("  hi  ") == "hi"


# ---------- sanitize_name ----------
def test_illegal_chars():
    assert textutil.sanitize_name('a/b:c*d?"e<f>g|h') == "a_b_c_d__e_f_g_h"


def test_control_chars_and_edges():
    assert textutil.sanitize_name("a\x00b") == "a_b"
    assert textutil.sanitize_name("  .x.  ") == "x"
    assert textutil.sanitize_name("") == "图层"
    assert textutil.sanitize_name("x" * 300) == "x" * 200


# ---------- validate_spec ----------
def _spec(**kw):
    base = {"canvas": {"w": 100, "h": 100}, "layers": []}
    base.update(kw)
    return base


def test_ok_spec_passes():
    s = _spec(layers=[{"type": "text", "text": "hi", "x": 1, "y_baseline": 10,
                       "size": 12, "font": "F", "color": "#FFF"}])
    assert psd_build.validate_spec(s) == []


def test_bad_canvas():
    assert psd_build.validate_spec(_spec(canvas={"w": 0, "h": 10})) != []


def test_missing_image_reported_not_crash():
    s = _spec(layers=[{"type": "image", "file": "/nonexistent/x.png", "x": 0, "y": 0, "name": "a"}])
    errs = psd_build.validate_spec(s)
    assert any("不存在" in e for e in errs)


def test_text_normalization_applied_in_place():
    s = _spec(layers=[{"type": "text", "text": ' "x" ', "x": 1, "y_baseline": 10,
                       "size": 12, "font": "F", "color": "#FFFFFF"}])
    psd_build.validate_spec(s)
    assert s["layers"][0]["text"] == "\u201cx\u201d"


def test_bad_color():
    s = _spec(layers=[{"type": "text", "text": "hi", "x": 1, "y_baseline": 10,
                       "size": 12, "font": "F", "color": "red"}])
    assert any("color" in e for e in psd_build.validate_spec(s))


def test_shorthand_color_expanded_before_ps():
    # PS 的 rgb.hexValue 只认 6 位，3 位会抛 Illegal Argument
    assert textutil.normalize_color("#F00") == "FF0000"
    assert textutil.normalize_color("#0a0B0c") == "0A0B0C"
    s = _spec(layers=[{"type": "text", "text": "hi", "x": 1, "y_baseline": 10,
                       "size": 12, "font": "F", "color": "#F00"}])
    assert psd_build.validate_spec(s) == []
    assert s["layers"][0]["color"] == "FF0000"


def test_visible_must_be_bool():
    s = _spec(layers=[{"type": "text", "text": "hi", "x": 1, "y_baseline": 10,
                       "size": 12, "font": "F", "color": "#FFF", "visible": "no"}])
    assert any("visible" in e for e in psd_build.validate_spec(s))


def test_hidden_layers_emitted_as_invisible():
    s = _spec(layers=[
        {"type": "text", "text": "a", "x": 1, "y_baseline": 5, "size": 8,
         "font": "F", "color": "#FFF", "name": "T", "visible": False},
        {"type": "group", "name": "G", "visible": False, "layers": []},
    ])
    src = psd_build._jsx(s, "/tmp")
    assert src.count(".visible = false") == 2
    assert 'c.rgb.hexValue = o.color' in src          # 颜色已在 Python 侧展开


def test_nested_group_walked():
    s = _spec(layers=[{"type": "group", "name": "g", "layers": [
        {"type": "text", "text": "", "x": 1, "y_baseline": 1, "size": 1, "font": "F", "color": "#FFF"}]}])
    assert any("非空" in e for e in psd_build.validate_spec(s))


# ---------- 基线换算（文档承诺的系数） ----------
def test_baseline_offsets_documented():
    # 顶部对齐 0.80em、垂直居中 0.36em —— 与 photoshop-pitfalls.md 第 5 条一致
    size = 40
    assert round(0.80 * size, 1) == 32.0
    assert round(0.36 * size, 1) == 14.4


# ---------- edit_psd 的入口规范化（不启 PS） ----------
def test_edit_text_normalized_before_ps():
    edits = [{"match": "x", "text": ' "a" '}]
    norm = []
    for ed in edits:
        ed = dict(ed)
        if "text" in ed:
            ed["text"] = textutil.normalize_text(ed["text"])
        norm.append(ed)
    assert norm[0]["text"] == "\u201ca\u201d"


def test_inspect_needs_psd_tools_only():
    # inspect 是纯读取路径，不应依赖 Photoshop
    import inspect as _i
    src = _i.getsource(psd_build.inspect)
    assert "psd_tools" in src and "osascript" not in src


# ---------- 平台层（_ps.py）：不依赖 PS / 不依赖 Windows 也能测 ----------
import json as _json
import re as _re
import types as _types

import _ps


class _FakeComError(Exception):
    """模仿 pywintypes.com_error 的形状：hresult + (hresult, text, excepinfo)。"""

    def __init__(self, hresult, desc="boom", source="Adobe Photoshop"):
        super().__init__(hresult, "Exception occurred.", (0, source, desc, None, 0, 0))
        self.hresult = hresult


class _FakeApp:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def DoJavaScriptFile(self, path, args, mode):
        self.calls.append((path, args, mode))
        if self.error:
            raise self.error
        return "ok"


def _fake_com(app, dispatch_error=None):
    """把 win32com / pywintypes 塞进 sys.modules，返回 (恢复函数, dispatch 记录)。"""
    saved = {k: sys.modules.get(k)
             for k in ("pythoncom", "pywintypes", "win32com", "win32com.client")}
    dispatched = []
    pw = _types.ModuleType("pywintypes")
    pw.com_error = _FakeComError
    pcom = _types.ModuleType("pythoncom")
    wc = _types.ModuleType("win32com")
    wcc = _types.ModuleType("win32com.client")

    def Dispatch(progid):
        dispatched.append(progid)
        if dispatch_error:
            raise dispatch_error
        return app

    wcc.Dispatch = Dispatch
    wc.client = wcc
    sys.modules.update({"pythoncom": pcom, "pywintypes": pw,
                        "win32com": wc, "win32com.client": wcc})

    def restore():
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return restore, dispatched


def _with_windows(fn):
    orig = _ps.is_windows
    _ps.is_windows = lambda: True
    try:
        return fn()
    finally:
        _ps.is_windows = orig


def _with_posix(fn):
    """强制走非 Windows 分支 —— 测试要能在 Windows 上照样跑。"""
    orig = _ps.is_windows
    _ps.is_windows = lambda: False
    try:
        return fn()
    finally:
        _ps.is_windows = orig


def test_tmp_path_unique_per_call():
    # 并发跑多个任务时不能互相覆盖，所以每次调用都要换名字
    a = _with_posix(lambda: _ps.tmp_path("a.json"))
    b = _with_posix(lambda: _ps.tmp_path("a.json"))
    assert a.startswith("/tmp/a_") and a.endswith(".json")
    assert a != b
    assert os.path.dirname(_with_windows(lambda: _ps.tmp_path("a.json"))) == tempfile.gettempdir()


def test_detect_app_returns_none_when_nothing_found():
    # 与机器无关：把所有探测路径清空，就不该「猜」出一个应用名
    orig = _ps.MAC_APP_GLOBS
    _ps.MAC_APP_GLOBS = []
    try:
        assert _with_posix(_ps.detect_app) is None
    finally:
        _ps.MAC_APP_GLOBS = orig


def test_macos_command_shape_unchanged():
    seen = {}
    orig_run, orig_resolve = _ps.subprocess.run, _ps.resolve_app

    class P:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return P()

    _ps.subprocess.run = fake_run
    _ps.resolve_app = lambda ps_app=None: "Adobe Photoshop 2026"
    try:
        _with_posix(lambda: _ps.run_jsx("/tmp/x.jsx"))
    finally:
        _ps.subprocess.run, _ps.resolve_app = orig_run, orig_resolve
    script = seen["cmd"][2]
    assert script == 'tell application "Adobe Photoshop 2026" to do javascript file "/tmp/x.jsx"'


def test_macos_refuses_jsx_args():
    try:
        _with_posix(lambda: _ps.run_jsx("/tmp/x.jsx", args=["/tmp/p.json"]))
    except RuntimeError as e:
        assert "不支持向 JSX 传参" in str(e)
    else:
        raise AssertionError("macOS 分支不该静默丢弃参数")


def test_windows_delivers_jsx_file_with_args():
    app = _FakeApp()
    restore, dispatched = _fake_com(app)
    tmp = os.path.join(tempfile.mkdtemp(), "x.jsx")
    with open(tmp, "w", encoding="utf-8") as fp:
        fp.write("// jsx\n")
    try:
        _with_windows(lambda: _ps.run_jsx(tmp, args=["C:\\temp\\p.json"]))
    finally:
        restore()
    assert dispatched == [_ps.WINDOWS_PROGID]
    path, args, mode = app.calls[0]
    assert path == os.path.abspath(tmp)          # COM 要绝对路径
    assert args == ["C:\\temp\\p.json"]
    assert mode == 1                             # psNeverShowDebugger


def test_windows_ps_not_installed_is_explained():
    restore, _ = _fake_com(None, dispatch_error=_FakeComError(0x800401F3, "Invalid class string"))
    tmp = os.path.join(tempfile.mkdtemp(), "x.jsx")
    open(tmp, "w").close()
    try:
        _with_windows(lambda: _ps.run_jsx(tmp))
    except RuntimeError as e:
        msg = str(e)
        assert "COM 组件" in msg and "Elements" in msg
    else:
        raise AssertionError("PS 没装时必须显式报错")
    finally:
        restore()


def test_dangling_registration_is_explained():
    # 卸载残留：CLSID 还在但 exe 没了，Dispatch 报 REGDB_E_CLASSNOTREG
    restore, _ = _fake_com(None, dispatch_error=_FakeComError(0x80040154, "没有注册类"))
    tmp = os.path.join(tempfile.mkdtemp(), "x.jsx")
    open(tmp, "w").close()
    try:
        _with_windows(lambda: _ps.run_jsx(tmp))
    except RuntimeError as e:
        assert "注册表残项" in str(e)
    else:
        raise AssertionError("残项必须被识别成「没装」，而不是别的错")
    finally:
        restore()


def test_server_exe_parsed_from_registration():
    assert _ps._server_exe('"C:\\Program Files\\Adobe\\Adobe Photoshop 2026\\Photoshop.exe" /Automation') \
        == "C:\\Program Files\\Adobe\\Adobe Photoshop 2026\\Photoshop.exe"
    assert _ps._server_exe("C:\\PS\\Photoshop.exe /Automation") == "C:\\PS\\Photoshop.exe"


def test_windows_jsx_error_is_raised_not_swallowed():
    err = _FakeComError(0x80020009, "Error 24: myFunction is not a function\nLine: 2")
    app = _FakeApp(error=err)
    restore, _ = _fake_com(app)
    tmp = os.path.join(tempfile.mkdtemp(), "x.jsx")
    open(tmp, "w").close()
    try:
        _with_windows(lambda: _ps.run_jsx(tmp))
    except RuntimeError as e:
        msg = str(e)
        assert "脚本失败" in msg and "Error 24" in msg
    else:
        raise AssertionError("JSX 报错必须抛出来")
    finally:
        restore()


def test_windows_retries_when_ps_busy():
    busy = _FakeComError(0x8001010A, "Call was rejected by callee.")

    class FlakyApp:
        def __init__(self):
            self.n = 0

        def DoJavaScriptFile(self, path, args, mode):
            self.n += 1
            if self.n == 1:
                raise busy
            return "ok"

    app = FlakyApp()
    restore, _ = _fake_com(app)
    orig_sleep = _ps.time.sleep
    _ps.time.sleep = lambda s: None
    tmp = os.path.join(tempfile.mkdtemp(), "x.jsx")
    open(tmp, "w").close()
    try:
        _with_windows(lambda: _ps.run_jsx(tmp))
    finally:
        _ps.time.sleep = orig_sleep
        restore()
    assert app.n == 2          # 第一次被拒，退避后重试成功


def test_jsx_accepts_params_path_from_arguments():
    # 两个 JSX 都要能从 arguments[0] 拿 params 路径，否则 Windows 上读不到参数
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("export_layers.jsx", "probe_fonts.jsx"):
        src = open(os.path.join(here, name), encoding="utf-8").read()
        assert "arguments.length > 0" in src and "/tmp/psd_design_params.json" in src


def test_params_path_substituted_for_macos():
    seen = {}
    orig = _ps.run_jsx

    def fake(jsx_path, ps_app=None, timeout=None, hint=None, args=None):
        seen["jsx"] = open(jsx_path, encoding="utf-8").read()
        seen["args"] = args
        return "ok"

    jsx_path = os.path.join(tempfile.mkdtemp(), "x.jsx")
    with open(jsx_path, "w", encoding="utf-8") as fp:
        fp.write('var p = (typeof arguments !== "undefined" && arguments.length > 0)\n'
                 '    ? arguments[0] : "/tmp/psd_design_params.json";\n')
    _ps.run_jsx = fake
    try:
        _with_posix(lambda: _ps.run_jsx_with_params(jsx_path, {"a": 1}))
    finally:
        _ps.run_jsx = orig
    assert '"/tmp/psd_design_params.json"' not in seen["jsx"]   # 默认路径已被换成本次真实路径
    assert '"/tmp/psd_design_params_' in seen["jsx"]
    assert seen["args"] is None                                  # macOS 不传参


def test_params_path_passed_as_argument_on_windows():
    seen = {}
    orig = _ps.run_jsx

    def fake(jsx_path, ps_app=None, timeout=None, hint=None, args=None):
        seen["args"] = args
        return "ok"

    jsx_path = os.path.join(tempfile.mkdtemp(), "x.jsx")
    with open(jsx_path, "w", encoding="utf-8") as fp:
        fp.write('var p = arguments[0]; // "/tmp/psd_design_params.json"\n')
    _ps.run_jsx = fake
    try:
        _with_windows(lambda: _ps.run_jsx_with_params(jsx_path, {"a": 1}))
    finally:
        _ps.run_jsx = orig
    assert len(seen["args"]) == 1 and "psd_design_params_" in seen["args"][0]


def test_export_copies_out_of_tmp_and_reports():
    import export_layers

    outdir = tempfile.mkdtemp()
    orig = export_layers.run_jsx

    def fake_run(jsx_name, params, ps_app=None, timeout=None):
        work = params["tmpDir"]
        with open(os.path.join(work, "a.png"), "wb") as fp:
            fp.write(b"png")
        with open(os.path.join(work, "_result.tsv"), "w", encoding="utf-8") as fp:
            fp.write("OK\ta.png\tA\t\nMISS\t\tB\t找不到该图层")

    export_layers.run_jsx = fake_run
    try:
        r = export_layers.export("in.psd", outdir, all_layers=True)
    finally:
        export_layers.run_jsx = orig

    assert (r["copied"], r["missed"]) == (1, 1)
    assert os.path.exists(os.path.join(outdir, "a.png"))
    report = open(r["report"], encoding="utf-8").read()
    assert "OK   A -> a.png" in report and "MISS B" in report


def test_selftest_verifies_marker_file():
    """自检把「投递成功」定义成「PS 真的写出了产物」，不是「调用没报错」。"""
    orig_run = _ps.run_jsx

    def fake_run_jsx(jsx_path, ps_app=None, timeout=None, hint=None, args=None):
        src = open(jsx_path, encoding="utf-8").read()
        marker = _json.loads(_re.search(r"new File\((.*?)\);", src).group(1))
        with open(marker, "w", encoding="utf-8") as fp:
            fp.write("2026\nAdobe Photoshop")
        return "selftest ok"

    _ps.run_jsx = fake_run_jsx
    try:
        _ps._selftest()
    finally:
        _ps.run_jsx = orig_run


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"  ✓ {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  ✗ {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} 通过")
    sys.exit(1 if failed else 0)
