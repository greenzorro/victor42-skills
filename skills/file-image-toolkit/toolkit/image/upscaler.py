"""
Created: 2026-12-01
Author: Victor Cheng
Email: hi@victor42.work
Description: 本地 AI 图像超分工具（基于 ONNX Runtime，支持 Mac CoreML / Windows DirectML / Linux CUDA / CPU，支持自动下载与校验模型权重）
"""

import argparse
from collections import defaultdict
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

current_dir = os.path.dirname(__file__)
sys.path.insert(0, os.path.dirname(current_dir))

from utils.basic import get_param_value, get_source_files
from utils.path import (
    PATH_DOWNLOADS,
    PATH_DOWNLOADS_FROM_WIN,
    get_platform,
)

SUPPORTED_EXTENSIONS = ["jpg", "jpeg", "png", "webp", "bmp", "tiff"]
OUTPUT_FORMATS = ["keep", "png", "webp", "jpg"]
ALPHA_FORMATS = {"png", "webp", "tiff", "avif"}
DEFAULT_MODE = "photo"
DEFAULT_SCALE = 4.0
DEFAULT_QUALITY = 92
WIN_ROUTINE_PYTHON_WSL = "/mnt/d/venvs/routine/Scripts/python.exe"

# 仅保留 2 个常备黄金权重，按各设备本地缓存，不放入跨设备同步目录
MODEL_REGISTRY = {
    "photo": {
        "name": "4xNomosUni_span_multijpg (FP32)",
        "filename": "4xNomosUni_span_multijpg_256_fp32.onnx",
        "url": "https://huggingface.co/Tomoali/4xNomosUni_span_multijpg-onnx/resolve/main/purephoto_nchw_256x256_fp32.onnx",
        "fallback_urls": [
            "https://hf-mirror.com/Tomoali/4xNomosUni_span_multijpg-onnx/resolve/main/purephoto_nchw_256x256_fp32.onnx",
        ],
        "sha256": "40d69000af0139f1b0fef058b187e11badcc8bf2dcb904fe0112fef289901778",
        "native_scale": 4,
        "description": "摄影、风景、建筑材质、商品图等真实影像（SPAN 轻量架构）",
    },
    "illust": {
        "name": "RealESRGAN_x4plus_anime_6B",
        "filename": "RealESRGAN_x4plus_anime_6B.onnx",
        "url": "https://huggingface.co/deepghs/imgutils-models/resolve/main/real_esrgan/RealESRGAN_x4plus_anime_6B.onnx",
        "fallback_urls": [
            "https://hf-mirror.com/deepghs/imgutils-models/resolve/main/real_esrgan/RealESRGAN_x4plus_anime_6B.onnx",
        ],
        "sha256": "2648cab4c4343541c1aa291c6754e9e8edbe7a813fffc2a677423dd12cb6b7f7",
        "native_scale": 4,
        "description": "插画、建筑线稿、版画、二次元、UI 与扁平图形（6B 残差块）",
    },
}


def get_cache_dir() -> str:
    """返回当前设备本地模型权重缓存目录（优先读取 ROUTINE_UPSCALER_CACHE）。"""
    env_dir = os.environ.get("ROUTINE_UPSCALER_CACHE", "").strip()
    if env_dir:
        return os.path.abspath(os.path.expanduser(env_dir))
    return os.path.join(os.path.expanduser("~"), ".cache", "routine-upscaler")


def get_install_hint(platform_type: str) -> str:
    """返回当前平台对应的 onnxruntime 安装命令提示。"""
    if platform_type in ("windows", "wsl"):
        return "pip uninstall -y onnxruntime && pip install onnxruntime-directml"
    return "pip install onnxruntime"


def import_onnxruntime(platform_type: str):
    """惰性导入 onnxruntime；缺失时给出按平台定制的自愈安装指引。"""
    try:
        import onnxruntime as ort  # type: ignore

        return ort
    except ImportError as exc:
        raise RuntimeError(
            f"未检测到 onnxruntime（当前平台: {platform_type}）。\n"
            f"请使用当前环境的 Python 安装：\n  {get_install_hint(platform_type)}"
        ) from exc


def compute_sha256(file_path: str) -> str:
    """计算文件 SHA256 十六进制摘要。"""
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_model(mode: str, no_download: bool = False) -> str:
    """定位本地模型权重；缺失时自动从公开源下载、校验 SHA256 并原子落盘。"""
    spec = MODEL_REGISTRY[mode]
    cache_dir = get_cache_dir()
    model_path = os.path.join(cache_dir, spec["filename"])
    expected_sha = spec["sha256"]

    if os.path.isfile(model_path):
        actual_sha = compute_sha256(model_path)
        if actual_sha == expected_sha:
            return model_path
        if no_download:
            raise RuntimeError(
                f"本地权重校验失败且已启用 --no-download: {model_path}\n"
                f"期望 SHA256: {expected_sha}\n实际 SHA256: {actual_sha}"
            )
        print(f"警告：本地缓存权重校验不一致，准备重新下载: {model_path}")

    if no_download:
        raise FileNotFoundError(
            f"本地缺少模式 '{mode}' 所需权重（且已启用 --no-download）:\n"
            f"  目标路径: {model_path}\n"
            f"  下载地址: {spec['url']}\n"
            f"  SHA256:   {expected_sha}"
        )

    os.makedirs(cache_dir, exist_ok=True)
    part_path = model_path + ".part"
    urls = [spec["url"], *spec.get("fallback_urls", [])]
    last_exc: Exception | None = None

    for idx, url in enumerate(urls):
        print(f"正在下载模型权重 [{mode}] {spec['name']} -> {model_path}")
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "routine-upscaler/1.0"},
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                total = resp.headers.get("Content-Length")
                total_bytes = int(total) if total and total.isdigit() else None
                downloaded = 0
                next_mark = 10
                with open(part_path, "wb") as out_f:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        downloaded += len(chunk)
                        if total_bytes:
                            pct = int(downloaded * 100 / total_bytes)
                            if pct >= next_mark:
                                print(
                                    f"  进度: {pct}% ({downloaded / 1048576:.1f} / {total_bytes / 1048576:.1f} MB)"
                                )
                                next_mark += 20
            actual_sha = compute_sha256(part_path)
            if actual_sha != expected_sha:
                raise RuntimeError(
                    f"下载权重 SHA256 校验失败: {spec['filename']}\n"
                    f"期望: {expected_sha}\n实际: {actual_sha}"
                )
            os.replace(part_path, model_path)
            print(f"权重就绪并已校验: {model_path}")
            return model_path
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            last_exc = exc
            if os.path.exists(part_path):
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            if idx + 1 < len(urls):
                print(f"提示：主源下载失败（{exc}），尝试镜像源回退...")
                continue

    raise RuntimeError(
        f"下载模型权重失败（主源及镜像均不可达）: {last_exc}\n"
        f"可手动从以下任一地址下载并放到 {model_path}:\n  " + "\n  ".join(urls)
    ) from last_exc


def normalize_input_path(path: str, platform_type: str) -> str:
    """清理用户输入路径，并在 WSL 下将 Windows 盘符路径转为 POSIX 路径。"""
    cleaned = path.strip().strip('"').strip("'")
    if platform_type == "wsl" and re.match(r"^[A-Za-z]:[\\/]", cleaned):
        try:
            res = subprocess.run(
                ["wslpath", "-u", cleaned],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except FileNotFoundError:
            pass
        drive = cleaned[0].lower()
        rest = cleaned[2:].lstrip("\\/").replace("\\", "/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    return os.path.abspath(os.path.expanduser(cleaned))


def to_windows_path(path: str) -> str:
    """在 WSL 下将路径转换为 Windows 侧 Python 可识别的盘符路径。"""
    if re.match(r"^(?:[A-Za-z]:\\|\\\\)", path):
        return path
    abs_path = os.path.abspath(path)
    try:
        res = subprocess.run(
            ["wslpath", "-w", abs_path],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except FileNotFoundError:
        pass
    match = re.match(r"^/mnt/([a-zA-Z])(/.*)?$", abs_path)
    if match:
        drive = match.group(1).upper()
        rest = (match.group(2) or "").lstrip("/").replace("/", "\\")
        return f"{drive}:\\{rest}" if rest else f"{drive}:\\"
    raise RuntimeError(f"无法将路径转换为 Windows 路径: {abs_path}")


def maybe_delegate_from_wsl(args: argparse.Namespace, src_path: str | None, dst_path: str | None) -> int | None:
    """在 WSL 下检测到 Windows routine 环境时，自动桥接调用 Windows 侧执行以启用 DirectML 硬件加速。"""
    if args.local_wsl or args.device == "cpu":
        return None
    if not os.path.isfile(WIN_ROUTINE_PYTHON_WSL):
        return None

    try:
        win_script = to_windows_path(os.path.abspath(__file__))
        cmd = [WIN_ROUTINE_PYTHON_WSL, win_script]
        if args.check:
            cmd.append("--check")
        else:
            if src_path is not None:
                cmd.extend(["--source", to_windows_path(src_path)])
            if dst_path is not None:
                cmd.extend(["--output", to_windows_path(dst_path)])
        cmd.extend(["--mode", args.mode])
        cmd.extend(["--scale", str(args.scale)])
        cmd.extend(["--format", args.format])
        cmd.extend(["--quality", str(args.quality)])
        cmd.extend(["--device", args.device])
        cmd.extend(["--dml-device-id", str(args.dml_device_id)])
        if args.tile:
            cmd.extend(["--tile", str(args.tile)])
        if args.recursive:
            cmd.append("--recursive")
        if args.no_download:
            cmd.append("--no-download")
        if args.dry_run:
            cmd.append("--dry-run")

        if args.dry_run:
            print(f"[演练][WSL→Windows DirectML] 命令: {subprocess.list2cmdline(cmd)}")
            return 0

        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, check=False)
        return res.returncode
    except RuntimeError as exc:
        print(f"提示：WSL 桥接 Windows 侧失败，自动回退为本地 WSL 执行（{exc}）")
        return None


def build_check_report(platform_type: str) -> tuple[dict, int]:
    """生成机器可读的环境与权重自检报告，返回 (报告字典, 建议退出码)。"""
    cache_dir = get_cache_dir()
    ort_ok = False
    ort_version = None
    available_providers: list[str] = []
    ort_error = None

    try:
        ort = import_onnxruntime(platform_type)
        ort_ok = True
        ort_version = getattr(ort, "__version__", None)
        available_providers = list(ort.get_available_providers())
    except RuntimeError as exc:
        ort_error = str(exc)

    pil_ok = True
    np_ok = True
    try:
        import PIL  # noqa: F401
    except ImportError:
        pil_ok = False
    try:
        import numpy  # noqa: F401
    except ImportError:
        np_ok = False

    models_status = {}
    for mode_key, spec in MODEL_REGISTRY.items():
        path = os.path.join(cache_dir, spec["filename"])
        cached = os.path.isfile(path)
        sha_ok = cached and (compute_sha256(path) == spec["sha256"])
        models_status[mode_key] = {
            "name": spec["name"],
            "filename": spec["filename"],
            "path": path,
            "cached": cached,
            "sha256_ok": sha_ok,
            "size_bytes": os.path.getsize(path) if cached else 0,
            "url": spec["url"],
            "sha256": spec["sha256"],
        }

    recommended_provider = "CPUExecutionProvider"
    if platform_type == "windows" and "DmlExecutionProvider" in available_providers:
        recommended_provider = "DmlExecutionProvider"
    elif platform_type == "mac" and "CoreMLExecutionProvider" in available_providers:
        recommended_provider = "CoreMLExecutionProvider"
    elif "CUDAExecutionProvider" in available_providers:
        recommended_provider = "CUDAExecutionProvider"

    ready = ort_ok and pil_ok and np_ok
    report = {
        "platform": platform_type,
        "python": sys.executable,
        "dependencies": {
            "onnxruntime": ort_ok,
            "onnxruntime_version": ort_version,
            "pillow": pil_ok,
            "numpy": np_ok,
        },
        "available_providers": available_providers,
        "recommended_provider": recommended_provider,
        "wsl_windows_bridge_available": (
            platform_type == "wsl" and os.path.isfile(WIN_ROUTINE_PYTHON_WSL)
        ),
        "cache_dir": cache_dir,
        "models": models_status,
        "install_hint": None if ready else get_install_hint(platform_type),
        "error": ort_error,
        "ready": ready,
    }
    return report, 0 if ready else 1


def resolve_provider_chain(
    ort,
    platform_type: str,
    device: str,
    dml_device_id: int,
) -> list[tuple[str, dict]]:
    """按当前平台与用户指定生成有序的执行器候选列表。"""
    available = set(ort.get_available_providers())

    if device == "cpu":
        return [("CPUExecutionProvider", {})]
    if device == "dml":
        if "DmlExecutionProvider" not in available:
            raise RuntimeError(
                "当前环境未启用 DmlExecutionProvider。"
                f"请先安装: {get_install_hint(platform_type)}"
            )
        return [("DmlExecutionProvider", {"device_id": dml_device_id})]
    if device == "coreml":
        if "CoreMLExecutionProvider" not in available:
            raise RuntimeError("当前环境未启用 CoreMLExecutionProvider。")
        return [("CoreMLExecutionProvider", {})]
    if device == "cuda":
        if "CUDAExecutionProvider" not in available:
            raise RuntimeError("当前环境未启用 CUDAExecutionProvider。")
        return [("CUDAExecutionProvider", {})]

    chain: list[tuple[str, dict]] = []
    if platform_type == "windows" and "DmlExecutionProvider" in available:
        chain.append(("DmlExecutionProvider", {"device_id": dml_device_id}))
    elif platform_type == "mac" and "CoreMLExecutionProvider" in available:
        chain.append(("CoreMLExecutionProvider", {}))
    elif platform_type in ("linux", "wsl") and "CUDAExecutionProvider" in available:
        chain.append(("CUDAExecutionProvider", {}))
    chain.append(("CPUExecutionProvider", {}))
    return chain


def create_session(ort, model_path: str, provider_name: str, provider_opts: dict):
    """创建单个执行器的 InferenceSession。"""
    sess_opts = ort.SessionOptions()
    sess_opts.log_severity_level = 3
    if provider_name == "DmlExecutionProvider":
        # DirectML 官方建议关闭内存模式复用并禁用 mem_pattern 避免部分驱动异常
        sess_opts.enable_mem_pattern = False
    providers = [(provider_name, provider_opts)] if provider_opts else [provider_name]
    return ort.InferenceSession(model_path, sess_options=sess_opts, providers=providers)


def safe_pad_for_tiling(img_arr, pad_top: int, pad_bottom: int, pad_left: int, pad_right: int):
    """对图像做稳健边界填充，避免极小图反射越界报错。"""
    import numpy as np

    h, w, _ = img_arr.shape
    if h > 1 and w > 1:
        # 逐次反射直到覆盖最大 pad，防止旧版/小图一次性 reflect 越界
        cur = img_arr
        rem_t, rem_b, rem_l, rem_r = pad_top, pad_bottom, pad_left, pad_right
        while rem_t > 0 or rem_b > 0 or rem_l > 0 or rem_r > 0:
            ch, cw, _ = cur.shape
            st = min(rem_t, ch - 1)
            sb = min(rem_b, ch - 1)
            sl = min(rem_l, cw - 1)
            sr = min(rem_r, cw - 1)
            cur = np.pad(cur, ((st, sb), (sl, sr), (0, 0)), mode="reflect")
            rem_t -= st
            rem_b -= sb
            rem_l -= sl
            rem_r -= sr
        return cur
    return np.pad(img_arr, ((pad_top, pad_bottom), (pad_left, pad_right), (0, 0)), mode="edge")


def run_onnx_tiled(
    session,
    rgb_uint8,
    native_scale: int,
    requested_tile: int,
    active_provider: str,
):
    """自适应固定尺寸或动态尺寸的通用分块 ONNX 超分推理，无缝拼接返回 RGB uint8。"""
    import numpy as np

    h, w, _ = rgb_uint8.shape
    in_meta = session.get_inputs()[0]
    out_meta = session.get_outputs()[0]
    in_name = in_meta.name
    out_name = out_meta.name
    in_shape = in_meta.shape
    in_dtype = np.float16 if "float16" in str(in_meta.type) else np.float32

    fixed_spatial = (
        len(in_shape) == 4
        and isinstance(in_shape[2], int)
        and isinstance(in_shape[3], int)
        and in_shape[2] > 0
        and in_shape[3] > 0
    )

    if fixed_spatial:
        tile_h, tile_w = int(in_shape[2]), int(in_shape[3])
    else:
        auto_tile = 512 if active_provider == "CUDAExecutionProvider" else 256
        tile_size = requested_tile if requested_tile > 0 else auto_tile
        tile_h = tile_w = tile_size

    pad_h = min(16, max(4, tile_h // 8))
    pad_w = min(16, max(4, tile_w // 8))
    step_h = max(16, tile_h - 2 * pad_h)
    step_w = max(16, tile_w - 2 * pad_w)

    img_f = rgb_uint8.astype(np.float32) / 255.0
    padded = safe_pad_for_tiling(img_f, pad_h, pad_h + tile_h, pad_w, pad_w + tile_w)

    out_h = h * native_scale
    out_w = w * native_scale
    out_img = np.zeros((out_h, out_w, 3), dtype=np.float32)

    for y0 in range(0, h, step_h):
        valid_h = min(step_h, h - y0)
        for x0 in range(0, w, step_w):
            valid_w = min(step_w, w - x0)
            tile = padded[y0 : y0 + tile_h, x0 : x0 + tile_w, :]
            nchw = np.transpose(tile, (2, 0, 1))[None, ...].astype(in_dtype, copy=False)
            pred = session.run([out_name], {in_name: nchw})[0]
            pred_hwc = np.transpose(pred[0], (1, 2, 0)).astype(np.float32, copy=False)

            oy0 = pad_h * native_scale
            ox0 = pad_w * native_scale
            ov_h = valid_h * native_scale
            ov_w = valid_w * native_scale
            out_img[y0 * native_scale : (y0 + valid_h) * native_scale, x0 * native_scale : (x0 + valid_w) * native_scale, :] = (
                pred_hwc[oy0 : oy0 + ov_h, ox0 : ox0 + ov_w, :]
            )

    return np.clip(out_img * 255.0 + 0.5, 0, 255).astype(np.uint8)


def infer_with_fallback(
    ort,
    model_path: str,
    provider_chain: list[tuple[str, dict]],
    rgb_uint8,
    native_scale: int,
    requested_tile: int,
    sessions_cache: dict,
) -> tuple[object, str]:
    """按候选执行器顺序执行推理，若硬件加速失败则自动平滑回退到后续执行器。"""
    last_exc = None
    for idx, (prov_name, prov_opts) in enumerate(provider_chain):
        try:
            cache_key = (model_path, prov_name, json.dumps(prov_opts, sort_keys=True))
            session = sessions_cache.get(cache_key)
            if session is None:
                session = create_session(ort, model_path, prov_name, prov_opts)
                sessions_cache[cache_key] = session
            result = run_onnx_tiled(
                session=session,
                rgb_uint8=rgb_uint8,
                native_scale=native_scale,
                requested_tile=requested_tile,
                active_provider=prov_name,
            )
            return result, prov_name
        except Exception as exc:
            last_exc = exc
            sessions_cache.pop(cache_key, None)
            if idx + 1 < len(provider_chain):
                next_prov = provider_chain[idx + 1][0]
                print(f"提示：{prov_name} 执行异常（{exc}），自动回退至 {next_prov}")
            continue
    raise RuntimeError(f"所有执行器均推理失败: {last_exc}") from last_exc


def resolve_target_format(src_file: str, requested_format: str) -> str:
    """确定目标输出格式。"""
    if requested_format != "keep":
        return requested_format.lower()
    ext = os.path.splitext(src_file)[1][1:].lower()
    if ext == "jpeg":
        return "jpg"
    return ext if ext in ("jpg", "png", "webp", "bmp", "tiff") else "png"


def build_output_path(
    src_file: str,
    target_dir: str,
    target_fmt: str,
    explicit_file_path: str | None = None,
) -> str:
    """构造非破坏性输出文件路径，绝不覆盖源文件。"""
    if explicit_file_path is not None:
        return explicit_file_path

    stem = os.path.splitext(os.path.basename(src_file))[0]
    candidate = os.path.join(target_dir, f"{stem}.{target_fmt}")
    if os.path.abspath(candidate) == os.path.abspath(src_file) or os.path.exists(candidate):
        idx = 1
        while True:
            suffix = "_upscaled" if idx == 1 else f"_upscaled_{idx}"
            alt = os.path.join(target_dir, f"{stem}{suffix}.{target_fmt}")
            if os.path.abspath(alt) != os.path.abspath(src_file) and not os.path.exists(alt):
                return alt
            idx += 1
    return candidate


def group_files_by_output_dir(
    src_path: str,
    files: list[str],
    dst_folder: str,
    recursive: bool,
) -> list[tuple[str, list[str]]]:
    """按目标输出目录分组待处理图片；递归模式保留相对子目录结构。"""
    if not recursive or os.path.isfile(src_path):
        return [(dst_folder, files)]

    groups: dict[str, list[str]] = defaultdict(list)
    for file_path in files:
        rel_dir = os.path.relpath(os.path.dirname(file_path), src_path)
        target_dir = dst_folder if rel_dir == "." else os.path.join(dst_folder, rel_dir)
        groups[target_dir].append(file_path)
    return sorted(groups.items(), key=lambda item: item[0])


def upscale_image_file(
    ort,
    src_file: str,
    dst_file: str,
    model_path: str,
    native_scale: int,
    target_scale: float,
    target_fmt: str,
    quality: int,
    provider_chain: list[tuple[str, dict]],
    requested_tile: int,
    sessions_cache: dict,
) -> tuple[tuple[int, int], tuple[int, int], str]:
    """超分单张图片，完整处理透明通道（RGBA）及非 4x 目标倍率缩放。"""
    import numpy as np
    from PIL import Image, ImageOps

    with Image.open(src_file) as raw_img:
        img = ImageOps.exif_transpose(raw_img)
        orig_w, orig_h = img.size

        has_alpha = img.mode in ("RGBA", "LA", "PA") or (
            img.mode == "P" and "transparency" in img.info
        )
        if has_alpha:
            rgba = img.convert("RGBA")
            rgb_np = np.array(rgba.convert("RGB"), dtype=np.uint8)
            alpha_img = rgba.getchannel("A")
        else:
            rgb_np = np.array(img.convert("RGB"), dtype=np.uint8)
            alpha_img = None

    up_rgb_np, used_provider = infer_with_fallback(
        ort=ort,
        model_path=model_path,
        provider_chain=provider_chain,
        rgb_uint8=rgb_np,
        native_scale=native_scale,
        requested_tile=requested_tile,
        sessions_cache=sessions_cache,
    )

    out_pil = Image.fromarray(up_rgb_np, mode="RGB")
    final_w = max(1, int(round(orig_w * target_scale)))
    final_h = max(1, int(round(orig_h * target_scale)))
    if out_pil.size != (final_w, final_h):
        out_pil = out_pil.resize((final_w, final_h), Image.Resampling.LANCZOS)

    if alpha_img is not None and target_fmt in ALPHA_FORMATS:
        up_alpha = alpha_img.resize((final_w, final_h), Image.Resampling.LANCZOS)
        out_pil.putalpha(up_alpha)

    os.makedirs(os.path.dirname(os.path.abspath(dst_file)), exist_ok=True)
    save_kwargs = {}
    if target_fmt == "jpg":
        if out_pil.mode != "RGB":
            out_pil = out_pil.convert("RGB")
        save_kwargs = {"format": "JPEG", "quality": quality, "optimize": True}
    elif target_fmt == "webp":
        save_kwargs = {"format": "WEBP", "quality": quality, "method": 6}
    elif target_fmt == "png":
        save_kwargs = {"format": "PNG", "optimize": True}
    elif target_fmt == "tiff":
        save_kwargs = {"format": "TIFF"}
    else:
        save_kwargs = {"format": "BMP"}

    out_pil.save(dst_file, **save_kwargs)
    return (orig_w, orig_h), (final_w, final_h), used_provider


def parse_args() -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(
        description="本地 AI 图像超分工具（ONNX Runtime 跨平台硬件加速，双常备权重，自动缓存）"
    )
    parser.add_argument(
        "--source",
        "-s",
        help="源图片文件或文件夹路径（必填）",
    )
    parser.add_argument(
        "--output",
        "-o",
        help="输出目录或输出文件路径（可选，默认输出到下载目录 Img_upscaled）",
    )
    parser.add_argument(
        "--mode",
        "-m",
        choices=list(MODEL_REGISTRY.keys()),
        default=DEFAULT_MODE,
        help="超分模型模式：photo（摄影/写实）或 illust（插画/线稿/UI），默认：photo",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=DEFAULT_SCALE,
        help=f"目标放大倍率（0 < scale <= 8，默认：{DEFAULT_SCALE}）",
    )
    parser.add_argument(
        "--format",
        "-f",
        choices=OUTPUT_FORMATS,
        default="keep",
        help="输出格式：keep（保持原格式）、png、webp、jpg（默认：keep）",
    )
    parser.add_argument(
        "--quality",
        "-q",
        type=int,
        default=DEFAULT_QUALITY,
        help=f"jpg/webp 输出质量 [1-100]（默认：{DEFAULT_QUALITY}）",
    )
    parser.add_argument(
        "--recursive",
        "-R",
        action="store_true",
        help="源路径为文件夹时递归扫描子目录并保留目录结构",
    )
    parser.add_argument(
        "--tile",
        type=int,
        default=0,
        help="动态尺寸模型的分块大小（0 表示按执行器自动选择；固定输入尺寸模型会自动遵循模型规格）",
    )
    parser.add_argument(
        "--device",
        choices=["auto", "dml", "coreml", "cuda", "cpu"],
        default="auto",
        help="推理执行器选择（默认：auto）",
    )
    parser.add_argument(
        "--dml-device-id",
        type=int,
        default=0,
        help="Windows DirectML GPU 设备序号（默认：0，通常为 Intel Iris Xe 核显）",
    )
    parser.add_argument(
        "--local-wsl",
        action="store_true",
        help="在 WSL 中禁用自动桥接 Windows 侧 venv，强制在 WSL 内本地执行",
    )
    parser.add_argument(
        "--no-download",
        action="store_true",
        help="缺失模型权重时不自动下载，直接提示路径与校验和",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="输出当前平台、依赖、硬件执行器与本地权重自检 JSON 并退出",
    )
    parser.add_argument(
        "--dry-run",
        "-d",
        action="store_true",
        help="演练模式：只打印待处理文件与目标路径，不下载权重、不创建目录或写入文件",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    if not (0 < args.scale <= 8.0):
        print(f"错误：--scale 必须在 (0, 8] 范围内，当前值: {args.scale}")
        sys.exit(1)
    if not (1 <= args.quality <= 100):
        print(f"错误：--quality 必须在 1 到 100 之间，当前值: {args.quality}")
        sys.exit(1)

    platform_type = get_platform()

    if args.check:
        if platform_type == "wsl":
            delegated = maybe_delegate_from_wsl(args, None, None)
            if delegated is not None:
                sys.exit(delegated)
        report, exit_code = build_check_report(platform_type)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        sys.exit(exit_code)

    src_raw = get_param_value(args, "source", prompt_text="源图片文件或文件夹路径")
    if not src_raw or not str(src_raw).strip():
        print("错误：未提供源路径")
        sys.exit(1)

    default_downloads = (
        PATH_DOWNLOADS_FROM_WIN if platform_type == "wsl" else PATH_DOWNLOADS
    )
    default_output = os.path.join(default_downloads, "Img_upscaled")
    dst_raw = get_param_value(args, "output", script_default=default_output)

    src_path = normalize_input_path(str(src_raw), platform_type)
    dst_path = normalize_input_path(str(dst_raw), platform_type)

    if not os.path.exists(src_path):
        print(f"错误：源路径不存在: {src_path}")
        sys.exit(1)

    if platform_type == "wsl":
        delegated = maybe_delegate_from_wsl(args, src_path, dst_path)
        if delegated is not None:
            sys.exit(delegated)

    files = get_source_files(
        src_path,
        allowed_extensions=SUPPORTED_EXTENSIONS,
        recursive=args.recursive,
    )
    if not files:
        if os.path.isfile(src_path):
            print(
                f"错误：不支持的图片格式: {src_path}（支持: {', '.join(SUPPORTED_EXTENSIONS)}）"
            )
            sys.exit(1)
        print(f"未在目录中找到支持的图片文件: {src_path}")
        sys.exit(0)

    explicit_file_out = None
    if os.path.isfile(src_path):
        dst_ext = os.path.splitext(dst_path)[1][1:].lower()
        if dst_ext in SUPPORTED_EXTENSIONS:
            explicit_file_out = dst_path

    mode = args.mode
    spec = MODEL_REGISTRY[mode]

    if args.dry_run:
        cache_model = os.path.join(get_cache_dir(), spec["filename"])
        cached = os.path.isfile(cache_model)
        print(f"[演练] 平台={platform_type} 模式={mode} ({spec['name']}) 倍率={args.scale}x 文件数={len(files)}")
        print(f"[演练] 本地权重={cache_model} ({'已缓存' if cached else '待首次自动下载'})")
        if explicit_file_out is not None:
            print(f"[演练] {src_path} -> {explicit_file_out}")
        else:
            for target_dir, batch_files in group_files_by_output_dir(src_path, files, dst_path, args.recursive):
                for f in batch_files:
                    fmt = resolve_target_format(f, args.format)
                    out_file = build_output_path(f, target_dir, fmt)
                    print(f"[演练] {f} -> {out_file}")
        sys.exit(0)

    try:
        ort = import_onnxruntime(platform_type)
        provider_chain = resolve_provider_chain(ort, platform_type, args.device, args.dml_device_id)
        model_path = ensure_model(mode, no_download=args.no_download)
    except (RuntimeError, FileNotFoundError) as exc:
        print(f"错误：{exc}")
        sys.exit(1)

    sessions_cache: dict = {}
    processed = 0
    for target_dir, batch_files in group_files_by_output_dir(src_path, files, dst_path, args.recursive):
        for f in batch_files:
            fmt = resolve_target_format(f, args.format)
            if explicit_file_out is not None:
                if args.format != "keep":
                    stem_dir = os.path.dirname(explicit_file_out)
                    stem = os.path.splitext(os.path.basename(explicit_file_out))[0]
                    out_file = os.path.join(stem_dir, f"{stem}.{fmt}")
                else:
                    out_file = explicit_file_out
                    ext_out = os.path.splitext(out_file)[1][1:].lower()
                    fmt = "jpg" if ext_out == "jpeg" else ext_out
            else:
                out_file = build_output_path(f, target_dir, fmt)

            try:
                (ow, oh), (fw, fh), used_prov = upscale_image_file(
                    ort=ort,
                    src_file=f,
                    dst_file=out_file,
                    model_path=model_path,
                    native_scale=spec["native_scale"],
                    target_scale=args.scale,
                    target_fmt=fmt,
                    quality=args.quality,
                    provider_chain=provider_chain,
                    requested_tile=args.tile,
                    sessions_cache=sessions_cache,
                )
                processed += 1
                print(
                    f"[{processed}/{len(files)}] {os.path.basename(f)} "
                    f"({ow}x{oh} -> {fw}x{fh}, {used_prov}) -> {out_file}"
                )
            except Exception as exc:
                print(f"错误：处理失败 {f}: {exc}")
                sys.exit(1)


if __name__ == "__main__":
    main()
