# -*- coding: utf-8 -*-
"""AI 广告批量工坊 —— 本地网页服务

第一阶段：新建项目 -> 拖入视频/场景图 -> 豆包看画面起短名 -> 按指令生成提示词。
第二阶段（未做）：自动打开即创生成视频。

存储约定：
  程序目录 platform/       放代码和配置（data/config.json、data/projects.json）
  数据目录 <存放位置>/<项目名>/  放素材、产品图、知识库、提示词、结果、指令.txt、状态.json
"""

import asyncio
import base64
import html
import io
import json
import mimetypes
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import httpx
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"                 # 程序自己的数据
CONFIG_FILE = DATA_DIR / "config.json"
REGISTRY_FILE = DATA_DIR / "projects.json"   # 项目索引：项目名 -> 磁盘路径
WEB_DIR = BASE_DIR / "web"

F_ASSETS = "素材"
F_MASKED = "打码视频"
F_PRODUCT = "产品图"
F_VIEWS = "人物三视图"
F_REF = "参考图"
F_AUDIO = "音频"
F_KNOWLEDGE = "知识库"
F_PROMPTS = "提示词"
F_RESULTS = "结果"
F_FAILED = "生成失败"          # 提交失败的视频单独另存，方便改了大小再替换
PROJECT_FOLDERS = [F_ASSETS, F_MASKED, F_PRODUCT, F_VIEWS, F_REF, F_AUDIO, F_KNOWLEDGE, F_PROMPTS, F_RESULTS, F_FAILED]
FILE_INSTRUCTION = "指令.txt"
FILE_STATE = "状态.json"
INSTRUCTION_HISTORY_LIMIT = 30   # 每个项目最多保留多少版历史指令

DEFAULT_ROOT = r"E:\AIGC项目"
DEFAULT_CONFIG = {
    "api_key": "",
    "base_url": "https://ark.cn-beijing.volces.com/api/v3",
    "model": "",
    "fps": 1,
    "root_dir": DEFAULT_ROOT,
    "auto_submit": False,
}

VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".m4v"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}

PROMPT_RULES = (
    "你是一个提示词输出器。"
    "只输出提示词正文：不要解释、不要标题、不要编号、不要列表符号、"
    "不要 Markdown 代码块、不要引号包裹、不要任何前后缀说明。"
    "若有【补充意见】，优先级高于项目指令。"
)

NAME_RULES = (
    "只输出一个中文短名，4 到 8 个字，概括画面里最主要的内容。"
    "不要引号、不要标点、不要序号、不要解释、不要换行。"
)

def bootstrap() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    load_config()
    load_projects()
    migrate_legacy()
    load_projects()


@asynccontextmanager
async def lifespan(_app):
    bootstrap()
    yield


app = FastAPI(title="AI 广告批量工坊", lifespan=lifespan)

PROJECTS: dict[str, dict] = {}   # id -> 项目状态（含磁盘路径）
REGISTRY: dict = {"items": []}
CONFIG: dict = dict(DEFAULT_CONFIG)
RUNNING: dict[str, asyncio.Task] = {}

# ---------------------------------------------------------------- 第二阶段：提交即创
AIC_HOST = "aic.oceanengine.com"
AIC_URL = "https://aic.oceanengine.com/tools/ai_material/reference?bpid=1668467084873735"
CDP_URL = "http://127.0.0.1:9222"
SHOT_SUB = "提交截图"          # 结果/提交截图/ 下放截图
SUBMIT_PENDING = "待提交"
SUBMIT_RUNNING_STATUS = "提交中"
SUBMIT_QUEUED = "已排队"
SUBMIT_FAILED = "失败"

SUBMIT_QUEUE: list[tuple[str, str]] = []   # (项目 id, 素材 id)，先进先出


def _cdp_alive(timeout: float = 1.5) -> bool:
    try:
        with socket.socket() as s:
            s.settimeout(timeout)
            return s.connect_ex(("127.0.0.1", 9222)) == 0
    except Exception:
        return False


def _cdp_http_ready(timeout: float = 2.0) -> bool:
    """端口在监听后，再确认 CDP 的 HTTP 接口能正常返回，避免抢跑连不上。"""
    try:
        with urllib.request.urlopen(CDP_URL + "/json/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


async def _connect_cdp(pw, tries: int = 3, delay: float = 2.0):
    """连接调试浏览器；偶发失败（浏览器瞬间忙／接口未就绪）时自动重试。"""
    last: Optional[Exception] = None
    for i in range(tries):
        try:
            return await pw.chromium.connect_over_cdp(CDP_URL)
        except Exception as e:
            last = e
            if i < tries - 1:
                await asyncio.sleep(delay)
    raise last


def _find_quark() -> Optional[Path]:
    candidates = [
        Path(r"E:\Quark\quark.exe"),
        Path(r"E:\Quark\Quark.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Quark" / "Quark.exe",
        Path(r"C:\Program Files\Quark\Quark.exe"),
        Path(r"C:\Program Files (x86)\Quark\Quark.exe"),
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _find_chrome() -> Optional[Path]:
    candidates = [
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


def _launch_cdp(timeout: float = 45) -> None:
    """没有调试端口时，自动用夸克或 Chrome 带 9222 起来。"""
    exe = _find_quark()
    if exe:
        subprocess.run(["taskkill", "/IM", "quark.exe", "/F"],
                       capture_output=True, creationflags=0x08000000)
        time.sleep(2)
        subprocess.Popen([str(exe), "--remote-debugging-port=9222"],
                         close_fds=True, creationflags=0x00000008 | 0x00000200)
    else:
        chrome = _find_chrome()
        if not chrome:
            raise SubmitError("没找到可用的浏览器，请先打开一个带调试端口 9222 的浏览器再点提交")
        subprocess.Popen(
            [str(chrome), "--remote-debugging-port=9222", "--no-proxy-server",
             f"--user-data-dir={BASE_DIR / 'browser_profile'}", "--no-first-run", AIC_URL],
            close_fds=True, creationflags=0x00000008)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _cdp_alive() and _cdp_http_ready():
            return
        time.sleep(0.5)
    raise SubmitError("浏览器已启动但 9222 端口没起来，请手动打开浏览器（带调试端口 9222）后再试")


SUBMIT_TASK: Optional[asyncio.Task] = None
SUBMIT_RUNNING = False
SUBMIT_CURRENT: Optional[dict] = None
SUBMIT_PAUSED = ""
SUBMIT_STOP = False
# 单条提交的硬超时：超过这个时间还没结束就强制中断，避免界面一直卡在「提交中」
SUBMIT_HARD_TIMEOUT = 240
# 视频超过这个大小就不自动上传了：Playwright 往页面里传大文件会卡很久
SUBMIT_MAX_MB = 80


# ---------------------------------------------------------------- 基础工具

def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def instruction_history(state: dict) -> list[dict]:
    """项目的历史指令，按时间从旧到新，最后一版就是当前指令。"""
    hist = state.get("instruction_history")
    return hist if isinstance(hist, list) else []


def record_instruction(state: dict, text: str, filename: str = "") -> None:
    """把一版指令记进历史：内容没变不重复记，最多保留限定条数。"""
    text = text or ""
    if not text.strip():
        return
    hist = instruction_history(state)
    if not isinstance(state.get("instruction_history"), list):
        state["instruction_history"] = hist = []
    if hist and hist[-1].get("text") == text:
        if filename and not hist[-1].get("filename"):
            hist[-1]["filename"] = filename
        return
    hist.append({"at": now_str(), "filename": filename or "", "chars": len(text), "text": text})
    if len(hist) > INSTRUCTION_HISTORY_LIMIT:
        del hist[: len(hist) - INSTRUCTION_HISTORY_LIMIT]


def load_config() -> None:
    global CONFIG
    CONFIG = {**DEFAULT_CONFIG, **read_json(CONFIG_FILE, {})}


def save_config() -> None:
    write_json(CONFIG_FILE, CONFIG)


def root_dir() -> Path:
    """存放位置（总根目录）。不存在就建；建不了就报错，不静默写到别处。"""
    raw = CONFIG.get("root_dir") or DEFAULT_ROOT
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise RuntimeError(f"存放位置必须是完整路径，例如 {DEFAULT_ROOT}")
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        if raw == DEFAULT_ROOT:
            # 别的电脑没有 E 盘时退到用户目录，避免一启动就报错
            p = Path.home() / "AIGC项目"
            p.mkdir(parents=True, exist_ok=True)
        else:
            raise RuntimeError(f"存放位置不可用：{p}（{e}）")
    return p


def sanitize_project_name(raw: str) -> str:
    """去掉 Windows 非法字符，去掉首尾空格和点，限制长度。"""
    name = (raw or "").strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name)
    name = name.strip(" .")
    name = re.sub(r"\s+", " ", name)
    return name[:40] or "未命名项目"


def unique_project_dir(root: Path, name: str) -> tuple[Path, str]:
    """项目重名自动加 -2、-3，绝不覆盖已有文件夹。"""
    final = name
    n = 2
    while (root / final).exists():
        final = f"{name}-{n}"
        n += 1
    return root / final, final


def next_project_id() -> str:
    nums = [int(e["id"]) for e in REGISTRY["items"] if str(e.get("id", "")).isdigit()]
    return f"{(max(nums) + 1) if nums else 1:02d}"


def project_path(pid: str) -> Path:
    item = PROJECTS.get(pid)
    if not item:
        raise HTTPException(404, "项目不存在")
    return Path(item["dir"])


def safe_sub_dir(pid: str, name: str) -> Path:
    """只允许访问项目内的固定子目录，防止路径越界。"""
    base = project_path(pid).resolve()
    sub = (base / name).resolve()
    if sub != base and base not in sub.parents:
        raise HTTPException(400, "路径越界，已阻止")
    if name not in PROJECT_FOLDERS:
        raise HTTPException(400, "子目录不存在")
    sub.mkdir(parents=True, exist_ok=True)
    return sub


def local_tree(state: dict) -> dict:
    base = Path(state["dir"])
    folders = []
    for name in PROJECT_FOLDERS:
        folder = base / name
        names = sorted(p.name for p in folder.iterdir() if p.is_file()) if folder.exists() else []
        folders.append({"key": name, "path": str(folder), "count": len(names), "files": names})
    files = []
    for fname in (FILE_INSTRUCTION, FILE_STATE):
        if (base / fname).exists():
            files.append(fname)
    return {"root": str(base), "folders": folders, "files": files}


def wf_usage(state: dict) -> dict:
    inp = sum(int(a.get("usage", {}).get("input_tokens", 0)) for a in state.get("assets", []))
    out = sum(int(a.get("usage", {}).get("output_tokens", 0)) for a in state.get("assets", []))
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}


def wf_public(state: dict) -> dict:
    # 历史指令可能很长，不进轮询返回，单独走 /instruction-history 接口
    snap = {k: v for k, v in state.items() if k != "instruction_history"}
    data = json.loads(json.dumps(snap, ensure_ascii=False))
    data.pop("instruction_internal", None)
    data["instruction_history_count"] = len(instruction_history(state))
    data["usage"] = wf_usage(state)
    data["local"] = local_tree(state)
    data["progress"] = {
        "total": len(state.get("assets", [])),
        "done": sum(1 for a in state.get("assets", []) if a.get("status") == "done"),
        "failed": sum(1 for a in state.get("assets", []) if a.get("status") == "failed"),
    }
    assets = state.get("assets", [])
    data["submit_progress"] = {
        "eligible": sum(1 for a in assets if a.get("status") == "done" and (a.get("prompt") or "").strip()),
        "pending": sum(1 for a in assets if a.get("submit_status") == SUBMIT_PENDING),
        "running": sum(1 for a in assets if a.get("submit_status") == SUBMIT_RUNNING_STATUS),
        "queued": sum(1 for a in assets if a.get("submit_status") == SUBMIT_QUEUED),
        "failed": sum(1 for a in assets if a.get("submit_status") == SUBMIT_FAILED),
    }
    data["submit_queue"] = {
        "running": SUBMIT_RUNNING,
        "current": SUBMIT_CURRENT,
        "waiting": len(SUBMIT_QUEUE),
        "paused": SUBMIT_PAUSED,
    }
    data["auto_submit"] = bool(CONFIG.get("auto_submit"))
    data["step1_status"] = (
        "running" if state.get("running")
        else ("done" if data["progress"]["total"] and data["progress"]["done"] == data["progress"]["total"] else "idle")
    )
    # 指令里有编号表时，每条显示“本条用：搭配N”（裂变项目按 fission_seq 取行）
    if assets:
        tables, _ = parse_fission_md(state.get("instruction") or "")
        if tables:
            for i, item in enumerate(data.get("assets", [])):
                k = int(item.get("fission_seq") or (i + 1))
                label = pair_labels(tables, k)
                if label:
                    item["pair_use"] = label
    return data


# ---------------------------------------------------------------- 项目的存与读

def write_project(state: dict) -> None:
    """把项目状态写进项目文件夹：指令.txt + 状态.json + 提示词/*.txt"""
    base = Path(state["dir"])
    base.mkdir(parents=True, exist_ok=True)
    (base / FILE_INSTRUCTION).write_text(state.get("instruction", "") or "", encoding="utf-8")

    prompt_dir = base / F_PROMPTS
    prompt_dir.mkdir(parents=True, exist_ok=True)

    assets_out = []
    for a in state.get("assets", []):
        item = {k: v for k, v in a.items() if k != "prompt"}
        prompt = a.get("prompt") or ""
        stem = Path(a.get("short_name") or "").stem
        if stem:
            pfile = f"{stem}.txt"
            target = prompt_dir / pfile
            if prompt:
                target.write_text(prompt, encoding="utf-8")
            elif target.exists():
                target.unlink()
            item["prompt_file"] = pfile if prompt else ""
        assets_out.append(item)

    payload = {
        "id": state["id"],
        "name": state["name"],
        "type": state["type"],
        "created_at": state.get("created_at", ""),
        "instruction_file": state.get("instruction_file", "") or "",
        "instruction_history": state.get("instruction_history", []),
        "extra_note": state.get("extra_note", "") or "",
        "assets": assets_out,
        "knowledge": state.get("knowledge", []),
        "product_image": state.get("product_image"),
        "product_order": state.get("product_order", 1),
        "shoot": state.get("shoot") or "none",
        "views": state.get("views", []),
        "views_order": state.get("views_order", 2),
        "audio": state.get("audio"),
        "audio_order": state.get("audio_order", 3),
        "ref_images": state.get("ref_images", []),
        "fission": state.get("fission") or None,
        "group": state.get("group", "") or "",
    }
    write_json(base / FILE_STATE, payload)


def save_registry() -> None:
    write_json(REGISTRY_FILE, REGISTRY)


def read_ref_images(data: dict) -> list[dict]:
    """读取参考图列表；兼容以前只存一张的旧格式。order 是用户自己选的顺序编号。"""
    items = data.get("ref_images")
    if not isinstance(items, list):
        old = data.get("ref_image")
        items = [{"filename": old.get("filename"), "file": old["file"], "note": ""}] \
            if isinstance(old, dict) and old.get("file") else []
    out = []
    for idx, it in enumerate(items, 1):
        if not isinstance(it, dict) or not it.get("file"):
            continue
        it.setdefault("id", uuid.uuid4().hex[:8])
        it.setdefault("note", "")
        try:
            it["order"] = int(it.get("order") or idx)
        except (TypeError, ValueError):
            it["order"] = idx
        out.append(it)
    return out


def ordered_refs(state: dict) -> list[dict]:
    """按用户选的编号排序，编号一样时保持上传先后。"""
    refs = [r for r in (state.get("ref_images") or []) if isinstance(r, dict) and r.get("file")]
    return sorted(refs, key=lambda r: int(r.get("order") or 999))


def read_project(entry: dict) -> dict:
    base = Path(entry["dir"])
    data = read_json(base / FILE_STATE, {}) or {}
    instruction = ""
    if (base / FILE_INSTRUCTION).exists():
        try:
            instruction = (base / FILE_INSTRUCTION).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            instruction = (base / FILE_INSTRUCTION).read_text(encoding="gbk", errors="ignore")

    assets = data.get("assets", [])
    for a in assets:
        a.setdefault("prompt", "")
        pfile = a.get("prompt_file") or ""
        if pfile:
            p = base / F_PROMPTS / pfile
            if p.exists():
                try:
                    a["prompt"] = p.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    a["prompt"] = p.read_text(encoding="gbk", errors="ignore")
        a.setdefault("usage", {"input_tokens": 0, "output_tokens": 0})
        a.setdefault("submit_status", SUBMIT_PENDING)
        a.setdefault("submit_error", "")
        a.setdefault("submit_at", "")
        a.setdefault("submit_task", "")
        a.setdefault("submit_shot", "")
        a.setdefault("trial_shot", "")
        a.setdefault("trial_error", "")
        a.setdefault("submit_duration", 0)
        if a.get("submit_status") == SUBMIT_RUNNING_STATUS:
            a["submit_status"] = SUBMIT_FAILED
            a["submit_error"] = a.get("submit_error") or "程序重启，提交中断。请先到即创确认这条有没有提交成功，再决定是否重置"
        if a.get("status") in {"uploading", "naming", "renaming", "prompting"}:
            a["status"] = "failed"
            a["error"] = a.get("error") or "程序重启，任务中断，请重新运行"

    # 老项目没有历史记录：把当前指令补成第一版，方便之后回退
    history = [h for h in (data.get("instruction_history") or [])
               if isinstance(h, dict) and (h.get("text") or "").strip()]
    if not history and instruction.strip():
        history = [{
            "at": data.get("created_at") or entry.get("created_at", ""),
            "filename": data.get("instruction_file", "") or "",
            "chars": len(instruction),
            "text": instruction,
        }]

    return {
        "id": entry["id"],
        "name": data.get("name") or entry.get("name") or base.name,
        "type": data.get("type") or entry.get("type") or "video",
        "dir": str(base),
        "instruction": instruction,
        "instruction_file": data.get("instruction_file", ""),
        "instruction_history": history,
        "extra_note": data.get("extra_note", "") or "",
        "assets": assets,
        "knowledge": data.get("knowledge", []),
        "product_image": data.get("product_image"),
        "product_order": int(data.get("product_order") or 1),
        "shoot": data.get("shoot") or "none",
        "views": data.get("views", []),
        "views_order": int(data.get("views_order") or 2),
        "audio": data.get("audio"),
        "audio_order": int(data.get("audio_order") or 3),
        "ref_images": read_ref_images(data),
        "fission": data.get("fission") or None,
        "group": data.get("group") or entry.get("group") or "",
        "running": False,
        "created_at": data.get("created_at") or entry.get("created_at", ""),
    }


def load_projects() -> None:
    global REGISTRY
    PROJECTS.clear()
    REGISTRY = read_json(REGISTRY_FILE, {"items": []})
    if not isinstance(REGISTRY.get("items"), list):
        REGISTRY = {"items": []}
    if not isinstance(REGISTRY.get("groups"), list):
        REGISTRY["groups"] = []
    for entry in list(REGISTRY["items"]):
        try:
            PROJECTS[entry["id"]] = read_project(entry)
        except Exception as e:
            print(f"读取项目失败：{entry} - {e}")


def register_project(state: dict) -> None:
    REGISTRY["items"].append({
        "id": state["id"],
        "name": state["name"],
        "dir": state["dir"],
        "type": state["type"],
        "group": state.get("group", "") or "",
        "created_at": state["created_at"],
    })
    save_registry()
    PROJECTS[state["id"]] = state


# ---------------------------------------------------------------- 旧数据迁移

def migrate_legacy() -> None:
    """把旧版 data/workflows 里的项目复制到新的存放位置，只做一次，原目录保留。"""
    marker = DATA_DIR / ".migrated"
    if marker.exists():
        return
    legacy = DATA_DIR / "workflows"
    if not legacy.exists():
        marker.write_text(now_str(), encoding="utf-8")
        return
    try:
        root = root_dir()
    except RuntimeError as e:
        print(f"跳过迁移：{e}")
        return

    existing = {e["id"] for e in REGISTRY["items"]}
    migrated = 0
    for d in sorted(legacy.iterdir()):
        f = d / "workflow.json"
        if not (d.is_dir() and f.exists()):
            continue
        old = read_json(f, None)
        if not old or old.get("id") in existing:
            continue
        name = sanitize_project_name(old.get("name") or "项目")
        target, final_name = unique_project_dir(root, name)
        try:
            for sub in PROJECT_FOLDERS:
                (target / sub).mkdir(parents=True, exist_ok=True)
            for sub_old, sub_new in (("files", F_ASSETS), ("knowledge", F_KNOWLEDGE), ("product", F_PRODUCT)):
                src = d / sub_old
                if src.exists():
                    for item in src.iterdir():
                        if item.is_file():
                            shutil.copy2(item, target / sub_new / item.name)

            state = {
                "id": old.get("id") or next_project_id(),
                "name": final_name,
                "type": old.get("type") or "video",
                "dir": str(target),
                "instruction": old.get("instruction", ""),
                "instruction_file": "",
                "assets": [],
                "knowledge": [],
                "product_image": None,
                "product_order": 1,
                "shoot": "none",
                "views": [],
                "views_order": 2,
                "audio": None,
                "audio_order": 3,
                "ref_images": [],
                "running": False,
                "created_at": old.get("created_at") or now_str(),
            }
            for a in old.get("assets", []):
                state["assets"].append({
                    "id": a.get("id"),
                    "original_name": a.get("original_name"),
                    "disk_name": a.get("disk_name"),
                    "short_name": a.get("short_name") or a.get("disk_name"),
                    "ai_name": a.get("ai_name", ""),
                    "status": a.get("status", "pending"),
                    "step": a.get("step", ""),
                    "prompt": a.get("prompt", ""),
                    "error": a.get("error", ""),
                    "usage": a.get("usage") or {"input_tokens": 0, "output_tokens": 0},
                    "size": a.get("size", 0),
                    "created_at": a.get("created_at", ""),
                })
            for k in old.get("knowledge", []):
                fname = Path(k.get("path", "")).name
                state["knowledge"].append({
                    "id": k.get("id"),
                    "filename": k.get("filename"),
                    "file": fname,
                    "chars": k.get("chars", 0),
                })
            pimg = old.get("product_image")
            if pimg:
                fname = Path(pimg.get("path", "")).name
                state["product_image"] = {"filename": pimg.get("filename"), "file": fname}

            record_instruction(state, state["instruction"], "")
            write_project(state)
            register_project(state)
            migrated += 1
            print(f"已迁移项目：{final_name}")
        except Exception as e:
            print(f"迁移失败 {d.name}：{e}")

    marker.write_text(now_str(), encoding="utf-8")


# ---------------------------------------------------------------- 豆包（火山方舟）

class ArkError(RuntimeError):
    pass


def err_text(e: Exception) -> str:
    """异常信息为空时补一句人话，避免界面只显示一个空的「失败」。"""
    msg = str(e).strip()
    if msg:
        return msg
    name = type(e).__name__
    hints = {
        "ReadTimeout": "豆包接口读取超时，重试即可",
        "ConnectTimeout": "连接豆包接口超时，检查网络后重试",
        "ConnectError": "连不上豆包接口，检查网络或代理后重试",
        "RemoteProtocolError": "豆包接口连接被中断，重试即可",
        "TimeoutError": "豆包接口超时，重试即可",
        "CancelledError": "任务被中断",
    }
    return f"{hints.get(name, '豆包接口异常，重试即可')}（{name}）"


def _api_key() -> str:
    key = (CONFIG.get("api_key") or "").strip()
    if not key:
        raise ArkError("还没填 API Key，请点右上角「设置」填写")
    return key


def _model() -> str:
    model = (CONFIG.get("model") or "").strip()
    if not model:
        raise ArkError("还没填模型 ID，请点右上角「设置」填写（例如 doubao-seed-2-1-pro-xxxxxx 或 ep-xxxxxx）")
    return model


def _is_kimi() -> bool:
    """Kimi 系列在火山方舟上只支持 Base64 传视频，不支持 file_id。"""
    return "kimi" in _model().lower()


def _headers() -> dict:
    return {"Authorization": f"Bearer {_api_key()}"}


def _http_error(prefix: str, r: httpx.Response) -> ArkError:
    detail = ""
    try:
        detail = json.dumps(r.json(), ensure_ascii=False)[:400]
    except Exception:
        detail = (r.text or "")[:400]
    hint = ""
    if r.status_code == 401:
        hint = "（API Key 不对或没权限）"
    elif r.status_code == 404:
        hint = "（模型 ID 或接入点不存在，或该模型没开通）"
    elif r.status_code == 429:
        hint = "（请求太频繁或额度用完）"
    elif r.status_code >= 500:
        hint = "（豆包服务端异常，稍后重试）"
    return ArkError(f"{prefix}失败：HTTP {r.status_code}{hint} {detail}")


async def ark_upload(path: Path, is_video: bool) -> str:
    # Kimi 系列只支持 Base64 传视频，不走 Files API（否则报 image input format error）
    if is_video and _is_kimi():
        raw = path.read_bytes()
        if len(raw) > 48 * 1024 * 1024:
            raise ArkError("Kimi 模型只支持 Base64 传视频，视频需小于 48MB，请压缩后重试或换回豆包模型")
        mime = mimetypes.guess_type(path.name)[0] or "video/mp4"
        return f"data:{mime};base64,{base64.b64encode(raw).decode()}"

    base = CONFIG["base_url"].rstrip("/")
    mime = mimetypes.guess_type(path.name)[0] or ("video/mp4" if is_video else "image/jpeg")
    data = {"purpose": "user_data"}
    if is_video:
        data["preprocess_configs[video][fps]"] = str(CONFIG.get("fps") or 1)

    # trust_env=False：不走系统/环境变量里的本地代理，直连火山（代理会让大文件上传卡死）
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30, read=300, write=300, pool=30),
                                 trust_env=False) as client:
        with open(path, "rb") as f:
            files = {"file": (path.name, f, mime)}
            r = await client.post(f"{base}/files", headers=_headers(), data=data, files=files)
        if r.status_code >= 400:
            raise _http_error("上传素材", r)
        file_id = r.json().get("id")
        if not file_id:
            raise ArkError(f"上传素材失败：返回里没有文件 ID {r.text[:200]}")

        if is_video:
            for _ in range(200):
                rr = await client.get(f"{base}/files/{file_id}", headers=_headers())
                if rr.status_code >= 400:
                    raise _http_error("查询上传状态", rr)
                st = (rr.json().get("status") or "").lower()
                if st in {"active", "processed", "ready"}:
                    return file_id
                if st in {"failed", "error"}:
                    raise ArkError("豆包处理视频失败，请换一个格式（推荐 mp4）后重试")
                await asyncio.sleep(1.5)
            raise ArkError("视频上传后处理超时（超过 5 分钟），请检查文件是否过大")
        return file_id


async def ark_ask(content: list[dict], instructions: str,
                  on_retry: Optional[Callable[[int, str], None]] = None) -> tuple[str, dict]:
    base = CONFIG["base_url"].rstrip("/")
    payload = {
        "model": _model(),
        "instructions": instructions,
        "input": [{"role": "user", "content": content}],
        # 关闭深度思考：思考 token 不产出内容却占掉大部分时间（实测 30.2s -> 8.8s）
        "thinking": {"type": "disabled"},
    }
    # 单批正常 40 秒左右；豆包偶尔整条请求假死，read 超时要短，卡住就尽快重试，不能干等 10 分钟
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=180, write=120, pool=30),
                                 trust_env=False) as client:
        last_err = None
        r = None
        for attempt in range(3):
            try:
                r = await client.post(f"{base}/responses", headers=_headers(), json=payload)
                break
            except (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError,
                    httpx.ConnectError, httpx.ConnectTimeout, httpx.TimeoutException) as e:
                last_err = e
                if attempt < 2:
                    if on_retry:
                        try:
                            on_retry(attempt + 1, err_text(e))
                        except Exception:
                            pass
                    await asyncio.sleep(2 * (attempt + 1))
        if r is None:
            raise ArkError(f"{err_text(last_err)}（已自动重试 3 次仍失败）") from last_err
    if r.status_code >= 400:
        raise _http_error("调用豆包", r)
    body = r.json()

    text = body.get("output_text") if isinstance(body.get("output_text"), str) else ""
    if not text:
        parts = []
        for item in body.get("output") or []:
            for c in item.get("content") or []:
                if c.get("type") in {"output_text", "text"} and c.get("text"):
                    parts.append(c["text"])
        text = "".join(parts)
    if not text.strip():
        raise ArkError(f"豆包返回了空内容：{json.dumps(body, ensure_ascii=False)[:300]}")

    u = body.get("usage") or {}
    usage = {
        "input_tokens": int(u.get("input_tokens", u.get("prompt_tokens", 0)) or 0),
        "output_tokens": int(u.get("output_tokens", u.get("completion_tokens", 0)) or 0),
    }
    return text.strip(), usage


def media_content(kind: str, source: str) -> dict:
    if kind == "video":
        # Kimi 用 Base64 data URL，豆包用 file_id
        if source.startswith("data:"):
            return {"type": "input_video", "video_url": source}
        return {"type": "input_video", "file_id": source}
    return {"type": "input_image", "image_url": source}


def image_data_url(path: Path) -> str:
    """图片转 data URL。像素超过豆包上限时先等比缩小，避免 400 InvalidParameter。"""
    data = path.read_bytes()
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    try:
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(data))
        if img.width * img.height > 20_000_000:
            scale = (20_000_000 / (img.width * img.height)) ** 0.5
            size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
            img = img.convert("RGB").resize(size, Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90)
            data = buf.getvalue()
            mime = "image/jpeg"
    except Exception:
        pass
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


async def ai_name(kind: str, source: str) -> tuple[str, dict]:
    content = [media_content(kind, source), {"type": "input_text", "text": "给这个画面起一个短名。"}]
    return await ark_ask(content, NAME_RULES)


_CN_DIGITS = "零一二三四五六七八九"


def cn_num(n: int) -> str:
    """1 -> 一，12 -> 十二，给参考图按顺序编号用。"""
    if n < 10:
        return _CN_DIGITS[n]
    if n == 10:
        return "十"
    if n < 20:
        return "十" + _CN_DIGITS[n - 10]
    if n < 100:
        tens, ones = divmod(n, 10)
        return _CN_DIGITS[tens] + "十" + (_CN_DIGITS[ones] if ones else "")
    return str(n)


async def ai_prompt(kind: str, source: str, instruction: str, knowledge: str,
                    ref_items: Optional[list[tuple[str, str, int, str]]] = None,
                    order_text: str = "", rules: str = PROMPT_RULES,
                    extra_note: str = "",
                    on_retry: Optional[Callable[[int, str], None]] = None) -> tuple[str, dict]:
    user_text = instruction
    if knowledge:
        user_text += "\n\n【参考资料】\n" + knowledge
    note_text = (extra_note or "").strip()
    if note_text:
        user_text += ("\n\n【补充意见（优先级高于上面的指令，两者冲突时一律以补充意见为准）】\n"
                      + note_text)
    content = [media_content(kind, source)]
    if order_text:
        content.append({"type": "input_text", "text": order_text})
    if ref_items:
        content.append({"type": "input_text",
                        "text": "下面是用户上传的参考图 / 参考视频，每个都标了它是图几或视频几。生成提示词时按“图一/视频二”这样的叫法引用，并用上每个标的用途。"})
        for src, note, order, ref_kind in ref_items:
            if ref_kind == "video":
                content.append(media_content("video", src))
                content.append({"type": "input_text",
                                "text": f"这是视频{cn_num(order)}（参考视频），用途：{note or '按项目指令里的说明使用'}"})
            else:
                content.append({"type": "input_image", "image_url": src})
                content.append({"type": "input_text",
                                "text": f"这是图{cn_num(order)}，用途：{note or '按项目指令里的说明使用'}"})
    content.append({"type": "input_text", "text": user_text})
    # 每个项目指令都不一样，这里不套固定框架校验，豆包返回什么就存什么
    return await ark_ask(content, rules, on_retry=on_retry)


# ---------------------------------------------------------------- 任务执行

def find_asset(state: dict, aid: str) -> Optional[dict]:
    for a in state.get("assets", []):
        if a["id"] == aid:
            return a
    return None


def knowledge_text(state: dict) -> str:
    chunks, total = [], 0
    base = Path(state["dir"]) / F_KNOWLEDGE
    for k in state.get("knowledge", []):
        p = base / (k.get("file") or "")
        if not p.exists():
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = p.read_text(encoding="gbk", errors="ignore")
        text = text.strip()
        if not text:
            continue
        if total + len(text) > 40000:
            text = text[: max(0, 40000 - total)]
        chunks.append(f"--- {k.get('filename')} ---\n{text}")
        total += len(text)
        if total >= 40000:
            break
    return "\n\n".join(chunks)


def sanitize_short_name(raw: str, fallback: str) -> str:
    text = (raw or "").strip().splitlines()[0] if (raw or "").strip() else ""
    text = re.sub(r"[\\/:*?\"<>|\r\n\t]", "", text)
    text = re.sub(r"[\s，。、！？；：,.!?;:'\"“”‘’（）()\[\]【】《》<>]", "", text)
    text = text.strip("-_ ")
    if not text:
        text = fallback
    return text[:12]


def unique_disk_name(folder: Path, base: str, ext: str, taken: set[str], current: str = "") -> str:
    candidate = f"{base}{ext}"
    i = 2
    while candidate in taken or ((folder / candidate).exists() and candidate != current):
        candidate = f"{base}-{i}{ext}"
        i += 1
    taken.add(candidate)
    return candidate


async def process_asset(state: dict, asset: dict, seq: int, keep_name: bool = False) -> None:
    pid = state["id"]
    assets_dir = safe_sub_dir(pid, F_ASSETS)
    path = assets_dir / asset["disk_name"]
    kind = "video" if state["type"] == "video" else "image"

    if not path.exists():
        raise ArkError(f"源文件不见了：{asset['disk_name']}，请重新拖入")

    asset.update(status="uploading", step="上传素材", error="")
    write_project(state)

    source = ""
    if kind == "video":
        source = await ark_upload(path, True)
    else:
        if path.stat().st_size > 10 * 1024 * 1024:
            raise ArkError(f"图片 {path.name} 超过 10MB，请压缩后再试")
        source = image_data_url(path)

    # 参考图：按用户选的编号排序；同编号=一组，提交时组内随机抽 1 张
    ref_items: list[tuple[str, str, int, str]] = []
    slot_desc: dict[int, list[str]] = {}
    if (state.get("product_image") or {}).get("file"):
        slot_desc.setdefault(int(state.get("product_order") or 1), []).append("产品图")
    live_views = [v for v in (state.get("views") or [])
                  if (Path(state["dir"]) / F_VIEWS / (v.get("file") or "")).exists()]
    if live_views:
        slot_desc.setdefault(int(state.get("views_order") or 2), []).append(
            f"人物三视图（共 {len(live_views)} 张，每次随机抽 1 张）")
    for it in ordered_refs(state):
        ref_path = Path(state["dir"]) / F_REF / (it.get("file") or "")
        if not ref_path.exists():
            continue
        note = (it.get("note") or "").strip()
        order = int(it.get("order") or 1)
        if ref_path.suffix.lower() in VIDEO_EXTS:
            ref_items.append((await ark_upload(ref_path, True), note, order, "video"))
            slot_desc.setdefault(order, []).append(f"参考视频（用途：{note or '按指令说明'}，同编号多个则随机抽 1 个）")
            continue
        if ref_path.stat().st_size > 10 * 1024 * 1024:
            raise ArkError(f"参考图 {it.get('filename') or ref_path.name} 超过 10MB，请压缩后再试")
        ref_items.append((image_data_url(ref_path), note, order, "image"))
        slot_desc.setdefault(order, []).append(f"参考图（用途：{note or '按指令说明'}，同编号多张则随机抽 1 张）")
    order_text = ""
    if slot_desc:
        parts = []
        for o, items in sorted(slot_desc.items()):
            name = f"视频{cn_num(o)}" if all(x.startswith("参考视频") for x in items) else f"图{cn_num(o)}"
            parts.append(name + " = " + "；".join(items))
        order_text = "本次会一起上传的参考素材编号（顺序不能乱）：" + "；".join(parts)

    # keep_name=True 时只重出提示词，不改名（覆盖原来的提示词）
    keep = bool(keep_name and asset.get("short_name"))
    usage1 = {"input_tokens": 0, "output_tokens": 0}
    if not keep:
        asset.update(status="naming", step="AI 正在看画面起名")
        write_project(state)
        raw_name, usage1 = await ai_name(kind, source)
        name = sanitize_short_name(raw_name, path.stem[:8])

        asset.update(status="renaming", step="重命名文件")
        write_project(state)
        used_names = {
            a.get("ai_name") for a in state["assets"]
            if a["id"] != asset["id"] and a.get("ai_name")
        }
        final_name = name
        n = 2
        while final_name in used_names:
            final_name = f"{name}-{n}"
            n += 1
        taken = {a["disk_name"] for a in state["assets"] if a["id"] != asset["id"]}
        if any(a.get("fission_seq") for a in state["assets"]):
            # 裂变项目：所有条目共用同一个视频文件，绝不能改名，否则其他条会“源文件不见了”
            asset["disk_name"] = path.name
            asset["short_name"] = f"{seq:03d}_{final_name}"
        else:
            new_disk = unique_disk_name(assets_dir, f"{seq:03d}_{final_name}", path.suffix.lower(), taken, current=path.name)
            old_path = path
            new_path = assets_dir / new_disk
            try:
                if new_path != old_path:
                    old_path.rename(new_path)
            except OSError as e:
                raise ArkError(f"重命名文件失败：{e}（可能文件正被其他程序占用）")
            asset["disk_name"] = new_disk
            asset["short_name"] = new_disk
        asset["ai_name"] = final_name
        asset["usage"] = usage1
        write_project(state)

    asset.update(status="prompting", step="AI 正在生成提示词")
    write_project(state)
    # 指令里有编号表时，只发「公共部分 + 第 N 条搭配」，不发整张表。
    # 裂变项目的单条重生成也走这里：按这条的序号只取对应搭配行，避免 AI 自己乱选。
    instruction = state.get("instruction", "")
    tables, public = parse_fission_md(instruction)
    if tables:
        k = int(asset.get("fission_seq") or seq)
        row_text = pair_row_text(tables, k)
        if row_text:
            instruction = (public + f"\n\n【本条搭配（第 {k} 条，只用这一行）】\n" + row_text).strip()
    prompt, usage2 = await ai_prompt(kind, source, instruction, knowledge_text(state),
                                     ref_items, order_text,
                                     extra_note=state.get("extra_note", ""))

    parts = split_variants(prompt)
    # 豆包可能一次吐多条，一条素材只保留第一条，避免一次提交塞进好几段
    asset["prompt"] = (parts[0] if parts else prompt).strip()
    asset["usage"] = {
        "input_tokens": usage1["input_tokens"] + usage2["input_tokens"],
        "output_tokens": usage1["output_tokens"] + usage2["output_tokens"],
    }
    if tables:
        asset["pair_use"] = pair_labels(tables, int(asset.get("fission_seq") or seq))
    asset["label_warning"] = ""
    asset.update(status="done", step="完成", error="", finished_at=now_str())
    write_project(state)


async def run_project(pid: str, keep_name: bool = False) -> None:
    state = PROJECTS.get(pid)
    if not state:
        return
    state["running"] = True
    state["started_at"] = now_str()
    write_project(state)
    try:
        for idx, asset in enumerate(list(state["assets"])):
            if asset.get("status") == "done":
                continue
            try:
                await process_asset(state, asset, idx + 1, keep_name)
            except Exception as e:
                asset["status"] = "failed"
                asset["error"] = err_text(e)
                asset["step"] = "失败"
                write_project(state)
    finally:
        state["running"] = False
        state["finished_at"] = now_str()
        write_project(state)
        RUNNING.pop(pid, None)
        # 全局开关打开时：第一步全部完成，直接接第二步提交
        total = len(state.get("assets", []))
        done = sum(1 for a in state.get("assets", []) if a.get("status") == "done")
        if CONFIG.get("auto_submit") and total and done == total:
            enqueue_eligible(state, trial=False)


# ---------------------------------------------------------------- 视频裂变：一条视频 + 指令 -> N 条提示词
# 参考视频只上传一份，N 条任务共用；每条只换提示词，时长按这条视频算。

FISSION_BATCH = 5
FISSION_RULES = (
    "你是一个提示词批量生成器。只输出 JSON 数组，不要解释、不要标题、不要代码块、不要任何前后缀文字。"
    '每个元素是一个对象：{"name": "4到8字中文短名", "prompt": "完整提示词正文"}。'
    "name 用 4 到 8 个汉字概括这一条的差异点；"
    "prompt 是可以整段粘贴到视频生成工具里的完整提示词，不要写编号、不要写“第几条”。"
    "若有【补充意见】，优先级高于项目指令。"
)


# --- 裂变指令里的「编号表」解析 ---
_TABLE_HEAD_RE = re.compile(r"^#{1,6}\s*表\s*[:：]\s*(.+?)\s*$")
_BRACKET_TABLE_HEAD_RE = re.compile(r"^【([^】]{1,20}表)】$")
_TABLE_ROW_RE = re.compile(r"^(?:[-*+]\s*|\d+[.、)]\s*)?【([^】]+)】")
_ROW_NN_RE = re.compile(r"^(.*?)(\d{2})$")
_MD_SEP_RE = re.compile(r"^:?-{2,}:?$")
_INDEX_HEADERS = ("编号", "序号")


def _table_head_name(s: str) -> Optional[str]:
    """识别表头：支持「##表：名称」，也支持「【搭配表】」。"""
    mh = _TABLE_HEAD_RE.match(s)
    if mh:
        return mh.group(1).strip()
    mb = _BRACKET_TABLE_HEAD_RE.match(s)
    if mb:
        return mb.group(1).strip()
    return None


def _abbr_from_table_name(name: str) -> str:
    """「搭配表」->「搭配」，用作搭配标签前缀。"""
    name = (name or "").strip()
    if name.endswith("表") and len(name) > 1:
        return name[:-1]
    return name


def _set_table_row(table: dict, nn: int, text: str) -> None:
    while len(table["rows"]) < nn:
        table["rows"].append("")
    table["rows"][nn - 1] = text


def _row_text_from_cells(cols: list[str], vals: list[str]) -> str:
    """把一行单元格拼成「花束：…；地垫：…」这种可读文本。"""
    parts = []
    for i, val in enumerate(vals):
        val = (val or "").strip()
        if not val:
            continue
        name = cols[i].strip() if i < len(cols) else f"列{i + 1}"
        parts.append(f"{name}：{val}")
    return "；".join(parts)


def _is_table_line(s: str) -> bool:
    """空行后判断下一行是否仍属于表格，决定表是否继续。"""
    return bool(s.startswith("|") or _TABLE_ROW_RE.match(s) or s in _INDEX_HEADERS)


def _collect_table_block(lines: list[str], i: int):
    """从表头下一行开始收集表块；表头后可能先隔一段说明文字，再出现表格。"""
    n = len(lines)
    block = []
    started = False  # 是否已经遇到表格本体
    while i < n:
        s = lines[i].strip()
        if _table_head_name(s) is not None:
            break
        if not started:
            if _is_table_line(s):
                started = True
            elif s == "":
                # 还没到表格：空行直接跳过，继续往下找表格
                i += 1
                continue
            else:
                # 表头下面的说明文字，收进 block，后面会归到公共部分
                block.append(lines[i])
                i += 1
                continue
        if s == "":
            j = i + 1
            while j < n and lines[j].strip() == "":
                j += 1
            if j < n and _is_table_line(lines[j].strip()):
                i = j
                continue
            break
        block.append(lines[i])
        i += 1
    return block, i


def _parse_pipe_table(block: list[str], table: dict) -> int:
    """解析 markdown 管道表：| 编号 | 花束 | 地垫 | ... |。"""
    cols = None
    count = 0
    for raw in block:
        s = raw.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not cells or all((not c) or _MD_SEP_RE.match(c) for c in cells):
            continue
        first = cells[0]
        if cols is None:
            if first in _INDEX_HEADERS:
                cols = cells[1:]
            continue
        if not first.isdigit():
            continue
        text = _row_text_from_cells(cols, cells[1:])
        if text:
            _set_table_row(table, int(first), text)
            count += 1
    if count:
        table["abbr"] = table["abbr"] or _abbr_from_table_name(table["name"])
    return count


def _parse_list_table(block: list[str], table: dict):
    """解析被复制成一格一行的表格：编号 / 列名… / 1 / 值… / 2 / 值…。"""
    idx = next((i for i, s in enumerate(block) if s.strip() in _INDEX_HEADERS), None)
    if idx is None:
        return 0, idx, idx
    cols = []
    j = idx + 1
    while j < len(block) and not re.fullmatch(r"\d+", block[j].strip()):
        name = block[j].strip()
        if name:
            cols.append(name)
        j += 1
    if not cols or j >= len(block):
        return 0, idx, idx

    k = j
    count = 0
    while k < len(block):
        first = block[k].strip()
        if not re.fullmatch(r"\d+", first):
            break
        vals = [block[q].strip() for q in range(k + 1, min(k + 1 + len(cols), len(block)))]
        if len(vals) < len(cols):
            break
        text = _row_text_from_cells(cols, vals)
        if not text:
            break
        _set_table_row(table, int(first), text)
        count += 1
        k += 1 + len(cols)
    if count:
        table["abbr"] = table["abbr"] or _abbr_from_table_name(table["name"])
    return count, idx, k


def _parse_table_block(block: list[str], table: dict, public: list[str]) -> None:
    """按 管道表 / 一格一行表 / 旧【搭配01】格式 依次尝试解析。"""
    if any(s.strip().startswith("|") for s in block):
        if _parse_pipe_table(block, table):
            for raw in block:
                if not raw.strip().startswith("|"):
                    public.append(raw)
            return

    if any(s.strip() in _INDEX_HEADERS for s in block):
        count, idx, end = _parse_list_table(block, table)
        if count:
            for raw in block[:idx]:
                public.append(raw)
            for raw in block[end:]:
                public.append(raw)
            return

    for raw in block:
        s = raw.strip()
        mr = _TABLE_ROW_RE.match(s)
        if not mr:
            public.append(raw)
            continue
        inner = mr.group(1)
        mn = _ROW_NN_RE.match(inner)
        abbr = mn.group(1).strip() if mn else inner.strip()
        nn = int(mn.group(2)) if mn else 0
        if abbr and not table["abbr"]:
            table["abbr"] = abbr
        if nn >= 1:
            _set_table_row(table, nn, raw.rstrip())


def parse_fission_md(md: str):
    """解析裂变指令 md，返回 (tables, 公共部分)。

    tables: [{"name": 表名, "abbr": 简称, "rows": [行文本, ...]}]，按 md 里出现顺序。
    公共部分: 去掉所有编号表（表头行 + 表内行）之后的剩余文本。
    没有编号表时 tables 为空，公共部分就是整个 md。

    支持三种写法：
      1. 「##表：搭配表」+「【搭配01】…」行
      2. 「【搭配表】」+ markdown 管道表（| 编号 | 花束 | … |）
      3. 「【搭配表】」+ 复制成一格一行的列表（编号 / 花束 / … / 1 / 值…）
    """
    tables = []
    public = []
    lines = (md or "").splitlines()
    i = 0
    n = len(lines)
    while i < n:
        s = lines[i].strip()
        name = _table_head_name(s)
        if name is not None:
            table = {"name": name, "abbr": "", "rows": []}
            tables.append(table)
            i += 1
            block, i = _collect_table_block(lines, i)
            _parse_table_block(block, table, public)
            continue
        public.append(lines[i])
        i += 1
    return tables, "\n".join(public).strip()


def _row_for(table: dict, k: int) -> str:
    """取第 k 条用到的该表行；行数不足时循环使用。"""
    rows = table["rows"]
    if not rows:
        return ""
    return rows[(k - 1) % len(rows)]


def pair_row_text(tables: list, k: int) -> str:
    """主工作流：取第 k 条各表对应的行，去掉【】标记后拼成一段。"""
    rows = []
    for t in tables:
        row = _row_for(t, k)
        if row:
            rows.append(re.sub(r"^\s*(?:[-*+]\s*|\d+[.、)]\s*)?【[^】]*】\s*", "", row).strip())
    return "\n".join(r for r in rows if r)


def pair_labels(tables: list, k: int) -> str:
    """第 k 条使用的搭配标签，如 搭配01；多张表用「、」连接。"""
    labels = []
    for t in tables:
        if not t["abbr"] or not t["rows"]:
            continue
        nn = ((k - 1) % len(t["rows"])) + 1
        labels.append(f"{t['abbr']}{nn:02d}")
    return "、".join(labels)


def build_batch_ask(public: str, tables: list, a: int, b: int, total: int) -> str:
    """拼出第 a 到第 b 条这一批的请求全文。"""
    m = b - a + 1
    if not tables:
        # 没有编号表时沿用原来的请求方式：只发公共部分 + 裂变任务说明
        return (
            f"{public}\n\n【本次裂变任务】同一条参考视频要裂变出 {total} 条不同的视频提示词，"
            f"现在只输出第 {a} 条到第 {b} 条，共 {m} 条，每条单独一份。"
            "要求：每条之间差异明显（场景、光线、动作、卖点侧重不同），不要照抄原文，不要写编号。"
        )
    parts = []
    if public:
        parts.append(public)
    parts.append(f"本批共{m}条，数组第1个元素对应第{a}条，依次类推，不许改序号，不许使用本批以外的内容。")
    for k in range(a, b + 1):
        seg = [f"第{k}条："]
        for t in tables:
            seg.append(_row_for(t, k))
        parts.append("".join(seg))
    parts.append(f"这次只输出第{a}到第{b}条，共{m}条。")
    if tables:
        abbrs = "、".join(t["abbr"] for t in tables if t["abbr"])
        parts.append(
            f"标签行（可选）：如果愿意，可以在每条 prompt 开头先写一行，例如「本条使用：{abbrs}01：」；"
            "写了的话每个简称后面跟两位序号，序号就是上面这一条对应的行号。"
            "写不写都可以，不写也没关系；正文里仍不要写编号、不要写第几条。"
        )
    return "\n\n".join(parts)


def strip_and_check(prompt: str, k: int, tables: list):
    """校验并删掉 prompt 开头的标签行。返回 (ok, cleaned, err)。

    标签行是可选的：没写就当通过，提示词原样保存；
    写了且序号对就删掉标签行；写了但序号不对才返回 ok=False（外层会重试）。
    """
    if not tables:
        return True, prompt, ""
    m = re.match(r"^\s*本条使用[:：]([^:：\n]*?)[:：]\s*(?:\n|$)", prompt)
    if not m:
        return True, prompt, ""
    # 标签行已识别，正文从这里开始（序号不对时也能直接保存正文）
    cleaned = prompt[m.end():].lstrip("\n").strip()
    label = m.group(1).strip()
    for t in tables:
        abbr = t["abbr"]
        if not abbr or not t["rows"]:
            continue
        expected = ((k - 1) % len(t["rows"])) + 1
        mm = re.search(re.escape(abbr) + r"(\d{2})", label)
        if not mm:
            return False, cleaned, f"标签里缺少表「{abbr}」的序号"
        actual = int(mm.group(1))
        if actual != expected:
            return False, cleaned, f"表「{abbr}」期望 {expected:02d}，实际 {actual:02d}"
    return True, cleaned, ""


def split_variants(text: str) -> list[str]:
    """豆包经常把多条提示词整段吐在一起，按“总时长N秒”切成独立条目。"""
    raw = (text or "").strip()
    marks = [m.start() for m in re.finditer(r"总时长\s*\d+(?:\.\d+)?\s*秒", raw)]
    if len(marks) <= 1:
        return [raw] if raw else []
    parts = []
    for i, start in enumerate(marks):
        end = marks[i + 1] if i + 1 < len(marks) else len(raw)
        piece = raw[start:end].strip()
        if piece:
            parts.append(piece)
    return parts


def parse_prompt_list(text: str) -> list[dict]:
    raw = (text or "").strip()
    raw = re.sub(r"```[a-zA-Z]*", "", raw).replace("```", "").strip()
    start, end = raw.find("["), raw.rfind("]")
    data = []
    if 0 <= start < end:
        try:
            data = json.loads(raw[start:end + 1])
        except Exception:
            data = []
    out = []
    if isinstance(data, list):
        for it in data:
            if not isinstance(it, dict):
                continue
            prompt = str(it.get("prompt") or "").strip()
            name = str(it.get("name") or "").strip()
            if not prompt:
                continue
            pieces = split_variants(prompt)
            for j, piece in enumerate(pieces):
                if len(piece) < 60:
                    continue
                out.append({"name": name if j == 0 else f"{name or '变体'}{j + 1}", "prompt": piece})
    else:
        # 模型没按 JSON 输出时，直接按段落切
        for i, piece in enumerate(split_variants(raw)):
            if len(piece) >= 60:
                out.append({"name": f"变体{i + 1}", "prompt": piece})
    return out


def fission_asset(aid: str, disk_name: str, seq: int,
                  masked_name: str = "", masked_original_name: str = "") -> dict:
    return {
        "id": aid,
        "original_name": masked_original_name or Path(disk_name).name,
        "disk_name": disk_name,
        "masked_name": masked_name,
        "masked_original_name": masked_original_name,
        "short_name": "",
        "ai_name": "",
        "status": "pending",
        "step": "等 AI 生成提示词",
        "prompt": "",
        "error": "",
        "usage": {"input_tokens": 0, "output_tokens": 0},
        "size": 0,
        "created_at": now_str(),
        "submit_status": SUBMIT_PENDING,
        "submit_error": "",
        "submit_at": "",
        "submit_task": "",
        "submit_shot": "",
        "trial_shot": "",
        "trial_error": "",
        "fission_seq": seq,
    }


async def run_fission(pid: str, start_at: int = 0) -> None:
    state = PROJECTS.get(pid)
    if not state:
        return
    state["running"] = True
    state["started_at"] = now_str()
    write_project(state)
    assets = state.get("assets", [])
    total = len(assets)
    try:
        video_path = Path(state["dir"]) / F_ASSETS / state["fission"]["video"]
        if not video_path.exists():
            raise ArkError("原视频不见了，请重新创建")
        masked_name = state["fission"].get("masked") or ""
        if masked_name and not (Path(state["dir"]) / F_MASKED / masked_name).exists():
            raise ArkError("打码视频不见了，请重新创建")
        state["fission"]["step"] = "上传原视频给豆包分析"
        write_project(state)
        source = await ark_upload(video_path, True)

        ref_items, order_text = [], ""
        pi = state.get("product_image") or {}
        if pi.get("file"):
            pp = Path(state["dir"]) / F_PRODUCT / pi["file"]
            if pp.exists():
                ref_items = [(image_data_url(pp), "产品图：画面中的产品必须与这张图一致", 1, "image")]
                order_text = "本次会一起上传：图一 = 产品图（画面中的产品必须与这张图一致）"

        instruction = state.get("instruction", "")
        tables, public = parse_fission_md(instruction)
        for t in tables:
            if t["rows"] and len(t["rows"]) < total:
                print(f"[裂变] 表「{t['name']}」只有 {len(t['rows'])} 行，裂变 {total} 条会按顺序循环使用")
        done = max(0, min(int(start_at), total))
        while done < total:
            batch = min(FISSION_BATCH, total - done)
            a, b = done + 1, done + batch
            usage = {"input_tokens": 0, "output_tokens": 0}
            pool: list[dict] = []
            for attempt in range(3):
                state["fission"]["step"] = f"AI 正在写第 {a}-{b} 条提示词"
                write_project(state)

                def _note_retry(n: int, why: str) -> None:
                    state["fission"]["step"] = (f"第 {a}-{b} 条请求无响应（{why}），"
                                                f"已自动重试 {n} 次，请稍等")
                    write_project(state)

                ask = build_batch_ask(public, tables, a, b, total)
                text, u = await ai_prompt("video", source, ask, "", ref_items, order_text,
                                          rules=FISSION_RULES,
                                          extra_note=state.get("extra_note", ""),
                                          on_retry=_note_retry)
                usage["input_tokens"] += u.get("input_tokens", 0)
                usage["output_tokens"] += u.get("output_tokens", 0)
                cand = parse_prompt_list(text)
                if not cand:
                    pool = []
                    continue
                pool = cand
                if all(strip_and_check(it["prompt"], a + j, tables)[0] for j, it in enumerate(pool)):
                    break
                if attempt < 2:
                    pool = []
            for j in range(batch):
                asset = assets[done]
                k = a + j
                if j < len(pool):
                    item = pool[j]
                    ok, prompt, err = strip_and_check(item["prompt"], k, tables)
                    if len(prompt) > 4800:      # 即创输入框上限 5000 字
                        prompt = prompt[:4800].rstrip()
                    nm = sanitize_short_name(item["name"], f"变体{k}")
                    asset["ai_name"] = nm
                    seq_no = int(asset.get("fission_seq") or k)
                    asset["short_name"] = f"{seq_no:03d}_{nm}"
                    asset["prompt"] = prompt
                    asset["status"] = "done"
                    asset["step"] = "完成"
                    asset["error"] = ""
                    asset["finished_at"] = now_str()
                    asset["usage"] = {
                        "input_tokens": usage["input_tokens"] // max(1, batch),
                        "output_tokens": usage["output_tokens"] // max(1, batch),
                    }
                    # 搭配标签由程序按序号自己写，不依赖 AI 输出
                    asset["pair_use"] = pair_labels(tables, k)
                    # AI 写了标签但重试后序号仍不对：不判失败，保存正文并标注
                    asset["label_warning"] = "" if ok else f"序号可能不对，请检查（{err}）"
                else:
                    asset["status"] = "failed"
                    asset["step"] = "失败"
                    asset["error"] = "AI 没有给出这一条，可以单独重新生成"
                done += 1
                write_project(state)
    except Exception as e:
        msg = err_text(e)
        for a in assets:
            if a.get("status") == "done":
                continue
            # 已经有提示词的保留为完成，别把能用的结果标成失败
            if (a.get("prompt") or "").strip():
                a["status"] = "done"
                a["step"] = "完成"
                a["error"] = ""
                continue
            a["status"] = "failed"
            a["step"] = "失败"
            a["error"] = msg
    finally:
        state["running"] = False
        state["finished_at"] = now_str()
        state.setdefault("fission", {})["step"] = "完成"
        write_project(state)
        RUNNING.pop(pid, None)
        ok = sum(1 for a in assets if a.get("status") == "done")
        if CONFIG.get("auto_submit") and ok:
            enqueue_eligible(state, trial=False)


@app.post("/api/fission")
async def create_fission(video: UploadFile = File(...),
                         masked: Optional[UploadFile] = File(None),
                         product: Optional[UploadFile] = File(None),
                         name: str = Form(""), instruction: str = Form(""),
                         count: int = Form(1), extra_note: str = Form(""),
                         group: str = Form("")):
    if not (instruction or "").strip():
        raise HTTPException(400, "先写指令：想怎么裂变、要什么画面")
    group = (group or "").strip()
    if group and not find_group(group):
        raise HTTPException(400, "工作空间不存在")
    if not (1 <= int(count) <= 30):
        raise HTTPException(400, "条数要在 1 到 30 之间")
    ext = Path(video.filename or "").suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, "原视频只支持 mp4 / mov 等常见视频格式")
    masked_ext = Path((masked.filename if masked else "") or "").suffix.lower()
    if not masked or not masked.filename:
        raise HTTPException(400, "还要同时上传打码视频：原视频发给 AI 分析，打码视频才是上传到即创的那份")
    if masked_ext not in VIDEO_EXTS:
        raise HTTPException(400, "打码视频只支持 mp4 / mov 等常见视频格式")
    try:
        root = root_dir()
    except RuntimeError as e:
        raise HTTPException(400, str(e))

    base_name = sanitize_project_name((name or "").strip() or f"视频裂变_{datetime.now():%m%d_%H%M}")
    target, final_name = unique_project_dir(root, base_name)
    try:
        for sub in PROJECT_FOLDERS:
            (target / sub).mkdir(parents=True, exist_ok=True)
        disk = f"ref{ext}"
        (target / F_ASSETS / disk).write_bytes(await video.read())
        masked_disk = f"masked{masked_ext}"
        (target / F_MASKED / masked_disk).write_bytes(await masked.read())
        product_info = None
        if product and product.filename:
            pext = Path(product.filename).suffix.lower()
            if pext not in IMAGE_EXTS:
                raise HTTPException(400, "产品图只支持 jpg / png / webp 等图片")
            (target / F_PRODUCT / f"product{pext}").write_bytes(await product.read())
            product_info = {"filename": product.filename, "file": f"product{pext}"}
    except HTTPException:
        raise
    except OSError as e:
        raise HTTPException(400, f"创建项目文件夹失败：{e}")

    n = int(count)
    state = {
        "id": next_project_id(),
        "name": final_name,
        "type": "video",
        "dir": str(target),
        "instruction": instruction.strip(),
        "extra_note": (extra_note or "").strip(),
        "assets": [fission_asset(uuid.uuid4().hex[:12], disk, i + 1,
                                 masked_disk, masked.filename or "") for i in range(n)],
        "knowledge": [],
        "product_image": product_info,
        "product_order": 1,
        # 固定为有人出镜：原视频给 AI 分析，打码视频上传到即创
        "shoot": "person",
        "views": [],
        "views_order": 2,
        "audio": None,
        "audio_order": 3,
        "ref_images": [],
        "running": False,
        "created_at": now_str(),
        "group": group,
        "fission": {"video": disk, "video_name": video.filename or "",
                    "masked": masked_disk, "masked_name": masked.filename or "",
                    "total": n, "step": "待生成提示词"},
    }
    record_instruction(state, state["instruction"], "")
    write_project(state)
    register_project(state)
    return {"id": state["id"], "name": final_name, "total": n}


@app.post("/api/workflows/{wid}/fission-run")
async def run_fission_prompts(wid: str):
    """裂变项目创建后不自动生成，等用户进详情页点「生成提示词」再开始。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if not state.get("fission"):
        raise HTTPException(400, "这不是视频裂变项目")
    if state.get("running"):
        raise HTTPException(400, "这个项目正在生成中")
    if not (CONFIG.get("api_key") or "").strip() or not (CONFIG.get("model") or "").strip():
        raise HTTPException(400, "先点右上角「设置」，填好 API Key 和模型 ID")
    state["running"] = True
    state["fission"]["step"] = "准备中"
    write_project(state)
    RUNNING[wid] = asyncio.create_task(run_fission(wid))
    return {"ok": True}


@app.post("/api/workflows/{wid}/fission-extend")
async def extend_fission(wid: str, payload: dict):
    """给已有裂变项目追加条数：只新生成追加的这几条，不影响已完成的提示词。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    fs = state.get("fission")
    if not fs:
        raise HTTPException(400, "这不是视频裂变项目")
    if state.get("running"):
        raise HTTPException(400, "正在生成中，等这一轮结束再追加")
    try:
        count = int(payload.get("count") or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "追加条数要是数字")
    if not (1 <= count <= 30):
        raise HTTPException(400, "追加条数要在 1 到 30 之间")
    if not (CONFIG.get("api_key") or "").strip() or not (CONFIG.get("model") or "").strip():
        raise HTTPException(400, "先点右上角「设置」，填好 API Key 和模型 ID")
    video_disk = fs.get("video") or ""
    masked_disk = fs.get("masked") or ""
    if not video_disk or not (Path(state["dir"]) / F_ASSETS / video_disk).exists():
        raise HTTPException(400, "原视频不见了，没法追加")
    if not masked_disk or not (Path(state["dir"]) / F_MASKED / masked_disk).exists():
        raise HTTPException(400, "打码视频不见了，没法追加")
    start = len(state.get("assets", []))
    new_assets = [
        fission_asset(uuid.uuid4().hex[:12], video_disk, start + i + 1,
                      masked_disk, fs.get("masked_name") or "")
        for i in range(count)
    ]
    state.setdefault("assets", []).extend(new_assets)
    fs["total"] = start + count
    state["running"] = True
    state["fission"]["step"] = "准备中"
    write_project(state)
    RUNNING[wid] = asyncio.create_task(run_fission(wid, start_at=start))
    return {"ok": True, "total": start + count, "added": count}


# ---------------------------------------------------------------- 第二阶段：提交到即创

class SubmitError(RuntimeError):
    def __init__(self, msg: str, shot: str = ""):
        super().__init__(msg)
        self.shot = shot


def shot_dir(state: dict) -> Path:
    d = Path(state["dir"]) / F_RESULTS / SHOT_SUB
    d.mkdir(parents=True, exist_ok=True)
    return d


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def video_seconds(path: Path) -> Optional[float]:
    """尽量读视频真实时长，读不出返回 None。"""
    try:
        import av
        with av.open(str(path)) as container:
            if container.duration:
                return container.duration / av.time_base
            for s in container.streams.video:
                if s.duration and s.time_base:
                    return float(s.duration * s.time_base)
    except Exception:
        pass
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
        frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        cap.release()
        if fps > 0 and frames > 0:
            return frames / fps
    except Exception:
        pass
    return None


def prompt_seconds(prompt: str) -> Optional[float]:
    """只认提示词里明确写的「总时长 / 时长 X 秒」。

    不能随便抓第一个「X秒」，因为提示词里常有「约第4秒」「最后2秒」这类
    时间轴描述，抓错了会把时长设成 4 秒。
    """
    text = prompt or ""
    for pat in (
        r"总时长[^0-9]{0,6}(\d+(?:\.\d+)?)\s*(?:秒钟|秒|s\b)",
        r"(?:视频|成片)(?:总)?时长[^0-9]{0,6}(\d+(?:\.\d+)?)\s*(?:秒钟|秒|s\b)",
        r"时长[^0-9]{0,6}(\d+(?:\.\d+)?)\s*(?:秒钟|秒|s\b)",
    ):
        m = re.search(pat, text, re.I)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                return None
    return None


def submit_video_file(state: dict, asset: dict) -> Path:
    """有人出镜时，真正上传到即创的是打码视频；否则用原视频。"""
    base = Path(state["dir"])
    masked = asset.get("masked_name") or ""
    if state.get("shoot") == "person" and masked and (base / F_MASKED / masked).exists():
        return base / F_MASKED / masked
    return base / F_ASSETS / (asset.get("disk_name") or "")


def stash_failed_video(state: dict, asset: dict, reason: str) -> str:
    """把提交失败的视频复制一份到「生成失败」文件夹，旁边写清失败原因。"""
    if state.get("type") != "video":
        return ""
    src = submit_video_file(state, asset)
    if not src.exists():
        return ""
    folder = Path(state["dir"]) / F_FAILED
    folder.mkdir(parents=True, exist_ok=True)
    stem = Path(asset.get("short_name") or asset.get("original_name") or asset.get("id") or "素材").stem
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", stem).strip(" .") or "素材"
    taken = {p.name for p in folder.iterdir() if p.is_file()}
    name = unique_disk_name(folder, stem, src.suffix.lower(), taken)
    shutil.copy2(src, folder / name)
    (folder / f"{Path(name).stem}.txt").write_text(
        f"素材：{asset.get('short_name') or asset.get('original_name') or ''}\n"
        f"失败原因：{reason}\n"
        f"视频原位置：{src}\n"
        f"处理办法：把这个视频改小（降分辨率或码率）后，在网页这条上点「替换视频」重选，替换后会自动退回待提交。\n"
        f"时间：{now_str()}\n",
        encoding="utf-8",
    )
    return name


def pick_duration(state: dict, asset: dict, prompt: str) -> int:
    """时长以提示词里明确写的为准；提示词没写才退回视频时长。最后限制在 4-30 秒。"""
    sec = prompt_seconds(prompt)
    if sec is None and state["type"] == "video":
        sec = video_seconds(submit_video_file(state, asset))
    if sec is None:
        sec = 5
    n = int(sec + 0.5)
    return max(4, min(30, n))


async def _shot(page, folder: Path, stem: str, tag: str) -> str:
    name = f"{stem}_{tag}_{datetime.now().strftime('%H%M%S')}.png"
    try:
        await page.screenshot(path=str(folder / name), full_page=False)
    except Exception:
        return ""
    # 另外单独存一张「上传区」局部截图：右侧任务列表是同账号所有人的，整页图容易看混
    try:
        box = page.locator(".multiple-select").first
        if await box.count():
            await box.screenshot(path=str(folder / name.replace(".png", "_素材区.png")))
    except Exception:
        pass
    return name


async def _prompt_text(page) -> str:
    """读提示词框里真正的文字。页面自带灰字占位提示，不能算内容。"""
    return await page.evaluate(
        """() => {
          const ed = document.querySelector('.aic-prompt-input');
          if (!ed) return '';
          return Array.from(ed.querySelectorAll('p[data-paragraph-node]'))
            .map(p => (p.innerText || '').trim())
            .join('\\n').trim();
        }"""
    )


async def _clear_prompt(page) -> None:
    ed = page.locator(".aic-prompt-input").first
    if await ed.count() == 0:
        raise SubmitError("找不到提示词输入框，页面可能改版了")
    if not await _prompt_text(page):
        return
    await ed.click()
    await page.keyboard.press("Control+A")
    await page.keyboard.press("Delete")
    await page.wait_for_timeout(500)
    if await _prompt_text(page):
        raise SubmitError("清空提示词失败，页面里还留着上一条的内容")


async def _apply_settings(page, duration: int) -> None:
    trigger = page.locator(".settings-trigger").first
    try:
        await trigger.click()
        panel = page.locator(".settings-panel").first
        await panel.wait_for(state="visible", timeout=10000)
    except Exception:
        raise SubmitError("打不开「比例 / 时长」设置面板")

    try:
        ratio = panel.locator(".ratio-item", has_text="9:16").first
        cls = (await ratio.get_attribute("class")) or ""
        if "active" not in cls:
            await ratio.click()
            await page.wait_for_timeout(400)
            cls = (await ratio.get_attribute("class")) or ""
            if "active" not in cls:
                raise SubmitError("比例没切成 9:16")
    except SubmitError:
        raise
    except Exception:
        raise SubmitError("找不到 9:16 比例选项")

    try:
        inp = panel.locator("input.ovui-input").first
        await inp.click()
        await page.keyboard.press("Control+A")
        await page.keyboard.type(str(duration))
        await page.keyboard.press("Tab")
        await page.wait_for_timeout(700)
    except Exception:
        raise SubmitError("设置视频时长失败")

    try:
        await trigger.click()
    except Exception:
        pass
    await page.wait_for_timeout(400)
    try:
        if await page.locator(".settings-panel").first.is_visible():
            await page.keyboard.press("Escape")
            await page.locator(".aic-prompt-input").first.click()
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(300)
    except Exception:
        pass

    trig_text = (_flat(await trigger.inner_text()) if await trigger.count() else "")
    if f"{duration}秒" not in trig_text:
        raise SubmitError(f"时长没设成 {duration} 秒（当前显示：{trig_text or '读不到'}）")


async def _preview_count(page) -> int:
    """左侧上传区里已有的素材数量（图片/视频/音频都算）。"""
    return await page.evaluate(
        """() => document.querySelectorAll('.multiple-select [class*="oral-r2v-preview"]').length"""
    )


_JS_DELETE_PREVIEW = """() => {
  const items = Array.from(document.querySelectorAll('.multiple-select [class*="oral-r2v-preview"]'));
  let clicked = 0;
  for (const it of items) {
    const btn = it.querySelector('[class*="delete"], [class*="close"], [class*="remove"]');
    if (btn) { btn.click(); clicked++; }
  }
  return clicked;
}"""


async def _clear_previews(page) -> None:
    """把上传区里上一条残留的素材删掉，保证每条开始前是空的。"""
    for _ in range(6):
        n = await _preview_count(page)
        if n == 0:
            return
        clicked = 0
        try:
            clicked = await page.evaluate(_JS_DELETE_PREVIEW)
        except Exception:
            clicked = 0
        if not clicked:
            # 删除按钮通常悬停才出现
            try:
                await page.locator('.multiple-select [class*="oral-r2v-preview"]').first.hover()
                await page.wait_for_timeout(400)
                clicked = await page.evaluate(_JS_DELETE_PREVIEW)
            except Exception:
                clicked = 0
        await page.wait_for_timeout(600)
        if not clicked and await _preview_count(page) >= n:
            break
    left = await _preview_count(page)
    if left:
        raise SubmitError(f"上传区里有 {left} 个上一条的素材没清掉，请手动点 × 清空后再提交")


_JS_TRIGGER_UPLOAD = """() => {
  const z = document.querySelector('.ovui-upload-view-drag__dropzone');
  if (z) z.click();
}"""

# 站点点上传时会临时创建一个 input[type=file] 再调它的 click()，
# 这里拦下 click()，只把 input 挂进页面打标，不让它弹 Windows 文件框
_JS_FILE_INPUT_FIX = """() => {
  if (window.__traeFileFix) return;
  window.__traeFileFix = true;
  const orig = HTMLInputElement.prototype.click;
  HTMLInputElement.prototype.click = function() {
    if (this.type === 'file') {
      this.setAttribute('data-trae-file', '1');
      if (!document.body.contains(this)) document.body.appendChild(this);
      return;
    }
    return orig.apply(this, arguments);
  };
}"""


async def _upload_files(page, files: list[Path]) -> None:
    """点左侧 + 号 -> 素材库弹窗 -> 本地上传 -> 选文件 -> 确定。"""
    tile = page.locator('.multiple-select > div[class*="bg-purple-gray-6"]').first
    if await tile.count() == 0:
        raise SubmitError("找不到上传区（参考内容旁的 + 号）")
    await tile.click()

    tab = page.locator(".ovui-tabs__tab", has_text="本地上传").first
    try:
        await tab.wait_for(state="visible", timeout=12000)
    except Exception:
        raise SubmitError("点上传区后没弹出素材库弹窗")
    if "active" not in ((await tab.get_attribute("class")) or ""):
        await tab.click()
        await page.wait_for_timeout(500)

    zone = page.locator(".ovui-upload-view-drag__dropzone").first
    try:
        await zone.wait_for(state="visible", timeout=10000)
    except Exception:
        raise SubmitError("素材库弹窗里找不到「点击上传，或拖拽文件到此处」的区域")

    paths = [str(p) for p in files]

    # 关键：整个流程只对同一个上传框调一次 set_input_files。
    # 之前重试会再塞一遍，导致同一条视频在列表里出现两次（一绿一红）。
    await page.evaluate(_JS_FILE_INPUT_FIX)
    inp = page.locator('input[data-trae-file="1"]').last
    if await inp.count() == 0:
        await page.evaluate(_JS_TRIGGER_UPLOAD)
        for _ in range(24):
            await page.wait_for_timeout(250)
            inp = page.locator('input[data-trae-file="1"]').last
            if await inp.count():
                break
    if await inp.count() == 0:
        raise SubmitError("素材库弹窗里没找到上传框，请重试")

    footer = page.locator(".list-lib-footer").first
    try:
        total_mb = sum(p.stat().st_size for p in files) / 1048576
    except Exception:
        total_mb = 0
    size_hint = f"（{len(files)} 个文件，{total_mb:.0f}MB）"

    # 网站处理完 change 后会把 input 从页面移除，Playwright 这时会报"元素已分离"，
    # 但文件其实已经传上去了。所以这里不因异常直接判失败，统一以弹窗里的"已选择"为准。
    # 但大文件在 Playwright 里可能一直不返回、也不触发 timeout，这里额外加硬边界。
    try:
        await asyncio.wait_for(inp.set_input_files(paths, timeout=20000), timeout=75)
    except asyncio.TimeoutError:
        raise SubmitError(f"75 秒内还没把文件送进即创{size_hint}，视频可能太大，请手动上传这条")
    except Exception:
        pass

    # 按你的要求：1 分钟内没传完就结束，交给你手动上传，不再干等
    deadline = asyncio.get_event_loop().time() + 60

    ok = False
    while asyncio.get_event_loop().time() < deadline:
        await page.wait_for_timeout(700)
        try:
            txt = _flat(await footer.inner_text())
        except Exception:
            txt = ""
        # 文案可能是「已选择1张图片，1个视频」，要按类目加起来
        if "已选择" in txt:
            part = txt[txt.find("已选择"):]
            nums = [int(n) for n in re.findall(r"(\d+)\s*(?:张图片|张图|个视频|个音频|个音乐|首音乐|个文件|个)", part)]
            if (sum(nums) if nums else 0) >= len(files):
                ok = True
                break
    if not ok:
        raise SubmitError(f"上传超过 1 分钟没完成{size_hint}，视频可能太大，请手动上传这条")

    try:
        await page.locator(".list-lib-footer button", has_text="确定").first.click()
    except Exception:
        raise SubmitError("素材库弹窗里点「确定」失败")

    n = 0
    while asyncio.get_event_loop().time() < deadline:
        n = await _preview_count(page)
        if n >= len(files):
            break
        await page.wait_for_timeout(700)
    if n < len(files):
        raise SubmitError(f"上传超过 1 分钟没完成{size_hint}，上传区只有 {n}/{len(files)} 个，视频可能太大，请手动上传这条")
    await page.wait_for_timeout(1200)
    # 缩略图真正渲染出来才算这块素材传成功，避免空占位被当成已上传
    for _ in range(30):
        ready = await page.evaluate(
            """() => {
              const box = document.querySelector('.multiple-select');
              if (!box) return false;
              const items = Array.from(box.querySelectorAll('[class*="oral-r2v-preview"]'));
              if (!items.length) return false;
              return items.every(el => {
                const m = el.querySelector('img,video');
                if (!m) return false;
                if (m.tagName === 'VIDEO') return m.readyState > 0 || !!m.poster;
                return m.complete && m.naturalWidth > 0;
              });
            }"""
        )
        if ready:
            break
        await page.wait_for_timeout(700)


async def _fill_prompt(page, prompt: str) -> None:
    ed = page.locator(".aic-prompt-input").first
    if await ed.count() == 0:
        raise SubmitError("找不到提示词输入框，页面可能改版了")
    await ed.click()
    await page.keyboard.press("Control+End")
    await page.keyboard.insert_text(prompt)
    await page.wait_for_timeout(800)
    got = await _prompt_text(page)
    if _flat(prompt)[:10] not in _flat(got):
        raise SubmitError("提示词没有完整填进去")


_JS_TOAST = """() => Array.from(document.querySelectorAll('.ovui-message, .ovui-toast, [class*="message-box"], [class*="toast"]'))
  .map(e => (e.innerText || '').trim()).filter(Boolean).join(' | ').slice(0, 200)"""

_JS_TASKS = """() => {
  const out = [];
  for (const t of Array.from(document.querySelectorAll('.jc-title'))) {
    const name = (t.innerText || '').trim();
    if (!name) continue;
    let el = t;
    let status = '';
    for (let i = 0; i < 10 && el; i++) {
      const names = el.querySelectorAll('.jc-title').length;
      if (names > 1) break;
      const s = el.innerText || '';
      if (s.includes('排队中') || s.includes('生成中') || s.includes('正在生成')) { status = s; break; }
      el = el.parentElement;
    }
    out.push({ name: name, status: status.slice(0, 200) });
  }
  return out;
}"""


async def submit_to_aic(state: dict, asset: dict, trial: bool) -> dict:
    """把一条素材提交到即创。试运行走完全部步骤但不点生成。"""
    base = Path(state["dir"])
    folder = shot_dir(state)
    stem = Path(asset.get("short_name") or asset.get("disk_name") or "素材").stem
    prompt = (asset.get("prompt") or "").strip()
    if not prompt:
        raise SubmitError("这条还没有提示词，不能提交")
    parts = split_variants(prompt)
    if len(parts) > 1:
        # 存的是旧数据（一条里塞了好几段），提交前只取第一段，免得整坨贴进输入框
        prompt = parts[0]

    # 产品图是可选的：传了就跟视频一起上传，没传就只传视频
    product_path: Optional[Path] = None
    product = state.get("product_image") or {}
    if product.get("file"):
        candidate = base / F_PRODUCT / product["file"]
        if candidate.exists():
            product_path = candidate

    files: list[Path] = []
    if state["type"] == "video":
        video_path = submit_video_file(state, asset)
        if not video_path.exists():
            raise SubmitError("这条的素材视频不见了，请重新拖入" if state.get("shoot") != "person"
                              else "这条的打码视频不见了，请补传")
        files.append(video_path)
        mb = video_path.stat().st_size / 1048576
        if mb > SUBMIT_MAX_MB:
            # 大文件交给浏览器自动传会长时间卡住，直接快速失败并说清楚怎么办
            raise SubmitError(
                f"这条视频 {mb:.0f}MB，超过自动上传上限 {SUBMIT_MAX_MB}MB，大文件自动传容易卡住。"
                f"请先压缩到 {SUBMIT_MAX_MB}MB 以内再提交，或在即创里手动上传这条")

    # 所有图片按用户填的编号排序上传：同编号=一组，组内随机抽 1 张
    slots: list[tuple[int, int, Path]] = []
    if product_path is not None:
        slots.append((int(state.get("product_order") or 1), 0, product_path))

    views = [v for v in (state.get("views") or [])
             if (base / F_VIEWS / (v.get("file") or "")).exists()]
    if views:
        slots.append((int(state.get("views_order") or 2), 1, base / F_VIEWS / random.choice(views)["file"]))

    ref_groups: dict[int, list[Path]] = {}
    for it in ordered_refs(state):
        p = base / F_REF / it["file"]
        if p.exists():
            ref_groups.setdefault(int(it.get("order") or 999), []).append(p)
    for order, paths in ref_groups.items():
        slots.append((order, 2, random.choice(paths)))

    # 背景音乐/配音：传了就跟其他素材一起上传到即创
    audio = state.get("audio") or {}
    if audio.get("file"):
        ap = base / F_AUDIO / audio["file"]
        if ap.exists():
            slots.append((int(state.get("audio_order") or 3), 3, ap))

    slots.sort(key=lambda s: (s[0], s[1]))
    files.extend(p for _, _, p in slots)

    duration = pick_duration(state, asset, prompt)

    def put_stage(text: str) -> None:
        """把当前步骤实时写给页面和接口，前端轮询就能看到进度。"""
        asset["submit_step"] = text
        if SUBMIT_CURRENT and SUBMIT_CURRENT.get("aid") == asset.get("id"):
            SUBMIT_CURRENT["stage"] = text

    stage = "连接夸克浏览器"
    put_stage(stage)
    if not _cdp_alive():
        put_stage("没有调试端口，自动重启夸克")
        await asyncio.to_thread(_launch_cdp)
        put_stage("夸克已启动，重新连接")
    pw = None
    browser = None
    page = None
    try:
        from playwright.async_api import async_playwright
        pw = await async_playwright().start()
        try:
            browser = await _connect_cdp(pw)
        except Exception as e:
            raise SubmitError(
                f"连不上调试浏览器（9222 端口）：{type(e).__name__} {str(e)[:100]}。"
                "先双击桌面「启动自动化浏览器.bat」，等即创页面打开、切好空间后再点提交")
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()

        stage = "找到你打开的即创页面"
        put_stage(stage)
        # 直接复用你已经打开好的即创页面，不新开标签、不改地址、不跳空间
        page = None
        for p in ctx.pages:
            u = p.url or ""
            if AIC_HOST in u and "/tools/ai_material/reference" in u:
                page = p
                break
        if page is None:
            raise SubmitError("夸克已带调试端口启动，但没找到即创页面。请在夸克里打开即创、切好空间，再点开始提交")
        page.set_default_timeout(15000)
        await page.bring_to_front()

        stage = "刷新即创页面"
        put_stage(stage)
        await page.reload(wait_until="domcontentloaded", timeout=60000)
        try:
            await page.wait_for_selector(".settings-trigger", timeout=45000)
        except Exception:
            raise SubmitError("刷新后没看到即创的输入区，可能登录已过期。请在夸克里重新登录即创后再试")

        stage = "检查登录状态"
        put_stage(stage)
        body_text = await page.inner_text("body")
        if "扫码登录" in body_text or "手机号登录" in body_text:
            raise SubmitError("即创登录已过期，请在夸克里重新登录后再试")
        if "验证码" in body_text:
            raise SubmitError("页面出现验证码，请手动处理后再试")

        stage = "检查页面是否为空"
        put_stage(stage)
        await page.wait_for_timeout(1500)
        await _clear_previews(page)
        await _clear_prompt(page)

        stage = "设置 9:16 和时长"
        put_stage(stage)
        await _apply_settings(page, duration)

        stage = "上传素材"
        try:
            total_mb = sum(p.stat().st_size for p in files) / 1048576 if files else 0
        except Exception:
            total_mb = 0
        put_stage(f"上传素材（{len(files)} 个，{total_mb:.0f}MB，等即创传完）")
        await _upload_files(page, files)

        stage = "填提示词"
        put_stage(stage)
        await _fill_prompt(page, prompt)

        stage = "点生成前复核"
        put_stage(stage)
        n_now = await _preview_count(page)
        if n_now != len(files):
            raise SubmitError(f"复核不通过：上传区里有 {n_now} 个素材，应该是 {len(files)} 个，已停下")
        got = await _prompt_text(page)
        if _flat(prompt)[:10] not in _flat(got):
            raise SubmitError("复核不通过：提示词框里的内容和要提交的不一致，已停下")
        if f"{duration}秒" not in _flat(await page.locator(".settings-trigger").first.inner_text()):
            raise SubmitError(f"复核不通过：时长不是 {duration} 秒，已停下")

        asset["submit_duration"] = duration
        write_project(state)

        if trial:
            shot = await _shot(page, folder, stem, "试运行")
            return {"trial": True, "shot": shot, "duration": duration}

        stage = "点「立即生成」"
        put_stage(stage)
        btn = page.locator("button", has_text="立即生成").first
        if await btn.count() == 0:
            raise SubmitError("找不到「立即生成」按钮，页面可能改版了")
        # 素材上传/处理要时间，按钮变亮之前点它不会有任何反应
        put_stage("等「立即生成」按钮变亮")
        ready = False
        for _ in range(90):
            if not await btn.is_disabled():
                ready = True
                break
            await page.wait_for_timeout(1000)
        if not ready:
            raise SubmitError("等了 90 秒「立即生成」还是灰的，素材可能没上传完，没敢点")
        if await btn.is_disabled():
            raise SubmitError("「立即生成」按钮是灰的，点不了（可能素材还没上传完）")
        # 点之前先等任务列表加载稳定，再记已有任务，避免把老任务或别人的任务当成自己的
        last_n, stable = -1, 0
        for _ in range(10):
            n_title = await page.locator(".jc-title").count()
            stable = stable + 1 if n_title == last_n else 0
            last_n = n_title
            if stable >= 2:
                break
            await page.wait_for_timeout(800)
        before = await page.eval_on_selector_all(
            ".jc-title", "els => els.map(e => (e.innerText||'').trim()).filter(Boolean)")
        await btn.click()
        # 从这里开始绝不再点第二次生成。只要点到了，就按「已提交」记，
        # 后面只是尽量补充任务信息，没确认到也不改判成失败
        shot = await _shot(page, folder, stem, "已点生成")

        await page.wait_for_timeout(1800)
        toast = ""
        try:
            toast = await page.evaluate(_JS_TOAST)
        except Exception:
            toast = ""
        if toast and any(k in toast for k in ("失败", "上限", "限制", "频繁", "不足", "超出")):
            return {"task": "", "status": "", "shot": shot, "duration": duration,
                    "note": f"已点生成，即创提示：{toast}（请到即创核对）"}
        try:
            modal = page.locator(".ovui-modal, .ovui-dialog").first
            if await modal.count() and await modal.is_visible():
                return {"task": "", "status": "", "shot": shot, "duration": duration,
                        "note": "已点生成，页面弹出了确认框，请到即创核对"}
        except Exception:
            pass

        stage = "确认排队中"
        put_stage(stage)
        deadline = asyncio.get_event_loop().time() + 90
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(2)
            try:
                items = await page.evaluate(_JS_TASKS)
            except Exception:
                # 点生成后页面可能自己跳转/重载，执行上下文会被销毁，等页面稳定再继续看
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=20000)
                    await page.wait_for_selector(".jc-title", timeout=20000)
                except Exception:
                    pass
                continue
            new = [x for x in items if x.get("name") and x["name"] not in before]
            if not new:
                continue
            if len(new) > 1:
                # 分不清哪条是自己的，就不记任务名，免得把别人的任务记到你头上
                return {"task": "", "status": "", "shot": shot, "duration": duration,
                        "note": f"已点生成；同时出现 {len(new)} 条新任务，未记录任务名，请到即创核对"}
            status_text = new[0].get("status") or ""
            if "排队中" in status_text or "生成中" in status_text:
                return {"task": new[0]["name"], "status": status_text,
                        "shot": shot, "duration": duration}
        return {"task": "", "status": "", "shot": shot, "duration": duration,
                "note": "已点生成；90 秒内没确认到「排队中」，请到即创核对（别重复点）"}

    except SubmitError as e:
        if not e.shot and page is not None:
            e.shot = await _shot(page, folder, stem, "失败")
        raise
    except Exception as e:
        msg = str(e).strip().splitlines()[0][:300] if str(e).strip() else e.__class__.__name__
        shot = await _shot(page, folder, stem, "失败") if page is not None else ""
        raise SubmitError(f"{stage}时出错：{msg}", shot)
    finally:
        try:
            if browser is not None:
                await browser.close()
        except Exception:
            pass
        try:
            if pw is not None:
                await pw.stop()
        except Exception:
            pass


def enqueue_eligible(state: dict, trial: bool = False, limit: int = 0,
                     ids: Optional[list[str]] = None) -> int:
    """把项目里能提交的条目加进全局队列；返回加入的条数。"""
    global SUBMIT_TASK
    eligible = [
        a for a in state.get("assets", [])
        if a.get("status") == "done"
        and (a.get("prompt") or "").strip()
        and a.get("submit_status") == SUBMIT_PENDING
    ]
    if ids:
        wanted = set(ids)
        eligible = [a for a in eligible if a.get("id") in wanted]
    if trial:
        eligible = eligible[:1]
    if limit > 0:
        eligible = eligible[:limit]
    if not eligible:
        return 0
    for a in eligible:
        SUBMIT_QUEUE.append((state["id"], a["id"]))
    if not SUBMIT_RUNNING:
        SUBMIT_TASK = asyncio.create_task(submit_worker(trial))
    return len(eligible)


async def submit_worker(trial: bool) -> None:
    global SUBMIT_RUNNING, SUBMIT_TASK, SUBMIT_CURRENT, SUBMIT_PAUSED, SUBMIT_STOP
    SUBMIT_RUNNING = True
    SUBMIT_PAUSED = ""
    try:
        while SUBMIT_QUEUE and not SUBMIT_STOP:
            pid, aid = SUBMIT_QUEUE.pop(0)
            state = PROJECTS.get(pid)
            asset = find_asset(state, aid) if state else None
            if not state or not asset:
                continue
            label = asset.get("short_name") or asset.get("original_name") or aid
            SUBMIT_CURRENT = {
                "pid": pid, "aid": aid,
                "project": state["name"], "asset": label,
                "trial": trial, "started_at": now_str(),
                "stage": "准备中",
            }
            asset["submit_status"] = SUBMIT_RUNNING_STATUS
            asset["submit_error"] = ""
            asset["trial_error"] = ""
            asset["trial_shot"] = ""
            write_project(state)
            try:
                # 兜底硬超时：页面某个操作不返回时不至于永远卡在「提交中」
                info = await asyncio.wait_for(submit_to_aic(state, asset, trial),
                                              timeout=SUBMIT_HARD_TIMEOUT)
                if trial:
                    asset["submit_status"] = SUBMIT_PENDING
                    asset["trial_shot"] = info.get("shot", "")
                    asset["submit_duration"] = info.get("duration", 0)
                else:
                    asset["submit_status"] = SUBMIT_QUEUED
                    asset["submit_at"] = now_str()
                    asset["submit_task"] = info.get("task", "")
                    asset["submit_shot"] = info.get("shot", "")
                    asset["submit_duration"] = info.get("duration", 0)
                    asset["submit_error"] = ""
                    note = (info.get("note") or "").strip()
                    asset["submit_step"] = note or "已排队"
                write_project(state)
            except asyncio.TimeoutError:
                minutes = SUBMIT_HARD_TIMEOUT // 60
                msg = (f"提交超过 {minutes} 分钟没完成，已强制中断（视频可能太大）。"
                       "请先到即创确认这条有没有生成，再决定要不要重新提交")
                if trial:
                    asset["submit_status"] = SUBMIT_PENDING
                    asset["trial_error"] = msg
                else:
                    asset["submit_status"] = SUBMIT_FAILED
                    asset["submit_error"] = msg
                    asset["submit_step"] = "失败"
                write_project(state)
                SUBMIT_PAUSED = f"{state['name']} · {label} 提交超时，后面的已取消，请先到即创核对"
                SUBMIT_QUEUE.clear()
                break
            except Exception as e:
                shot = getattr(e, "shot", "") or ""
                if trial:
                    asset["submit_status"] = SUBMIT_PENDING
                    asset["trial_error"] = str(e)
                    if shot:
                        asset["trial_shot"] = shot
                else:
                    asset["submit_status"] = SUBMIT_FAILED
                    asset["submit_error"] = str(e)
                    asset["submit_step"] = "失败"
                    if shot:
                        asset["submit_shot"] = shot
                    if not any(k in str(e) for k in ("登录", "验证码")):
                        try:
                            asset["failed_file"] = await asyncio.to_thread(
                                stash_failed_video, state, asset, str(e))
                        except Exception:
                            asset["failed_file"] = ""
                write_project(state)
                # 只有登录/验证码这类必须人工处理的问题才整队停下，普通失败接着跑下一条
                if any(k in str(e) for k in ("登录", "验证码", "连不上夸克", "没找到已打开的即创页面")):
                    SUBMIT_PAUSED = f"{state['name']} · {label} 提交失败，需要你处理：{e}"
                    SUBMIT_QUEUE.clear()
                    break
                continue
    finally:
        SUBMIT_RUNNING = False
        SUBMIT_CURRENT = None
        SUBMIT_TASK = None
        SUBMIT_STOP = False


# ---------------------------------------------------------------- 接口：设置

@app.get("/api/config")
async def get_config():
    key = CONFIG.get("api_key") or ""
    masked = (key[:4] + "****" + key[-4:]) if len(key) > 10 else ("已填写" if key else "")
    return {
        "api_key_masked": masked,
        "has_key": bool(key),
        "base_url": CONFIG.get("base_url"),
        "model": CONFIG.get("model"),
        "fps": CONFIG.get("fps", 1),
        "root_dir": CONFIG.get("root_dir") or DEFAULT_ROOT,
        "root_ok": Path(CONFIG.get("root_dir") or DEFAULT_ROOT).exists(),
        "auto_submit": bool(CONFIG.get("auto_submit")),
    }


@app.post("/api/config")
async def set_config(payload: dict):
    notice = ""
    api_key = (payload.get("api_key") or "").strip()
    if api_key:
        CONFIG["api_key"] = api_key
    if payload.get("base_url") is not None:
        CONFIG["base_url"] = (payload.get("base_url") or DEFAULT_CONFIG["base_url"]).strip().rstrip("/")
    if payload.get("model") is not None:
        CONFIG["model"] = (payload.get("model") or "").strip()
    if payload.get("fps") is not None:
        try:
            CONFIG["fps"] = max(0.1, min(5.0, float(payload.get("fps"))))
        except (TypeError, ValueError):
            CONFIG["fps"] = 1
    if payload.get("auto_submit") is not None:
        CONFIG["auto_submit"] = bool(payload.get("auto_submit"))

    new_root = (payload.get("root_dir") or "").strip()
    if new_root:
        p = Path(new_root).expanduser()
        if not p.is_absolute():
            raise HTTPException(400, "存放位置要填完整路径，例如 E:\\AIGC项目")
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise HTTPException(400, f"这个位置不能用：{p}（{e}）")
        if str(p) != str(Path(CONFIG.get("root_dir") or DEFAULT_ROOT)):
            CONFIG["root_dir"] = str(p)
            notice = "存放位置已更新。已有项目不会搬家，只对新建的项目生效。"
    save_config()
    return {"ok": True, "notice": notice}


# ---------------------------------------------------------------- 接口：项目

def project_item(state: dict) -> dict:
    return {
        "id": state["id"],
        "name": state["name"],
        "type": state["type"],
        "fission": bool(state.get("fission")),
        "group": state.get("group", "") or "",
        "dir": state["dir"],
        "asset_count": len(state.get("assets", [])),
        "running": state.get("running", False),
        "created_at": state.get("created_at", ""),
        "usage": wf_usage(state),
        "progress": wf_public(state)["progress"],
    }


@app.get("/api/workflows")
async def list_projects():
    items = [project_item(s) for s in
             sorted(PROJECTS.values(), key=lambda x: x.get("created_at", ""), reverse=True)]
    groups = []
    for g in REGISTRY.get("groups", []):
        count = sum(1 for s in PROJECTS.values() if (s.get("group") or "") == g.get("id"))
        groups.append({**g, "count": count})
    return {"items": items, "groups": groups, "root_dir": CONFIG.get("root_dir")}


@app.post("/api/groups")
async def create_group(payload: dict):
    """把选中的项目收进一个文件夹，首页只显示这个文件夹。"""
    raw = (payload.get("name") or "").strip()
    if not raw:
        raise HTTPException(400, "先写工作空间名字")
    ids = payload.get("ids") or []
    if not isinstance(ids, list):
        raise HTTPException(400, "项目列表格式不对")
    members = [PROJECTS[i] for i in ids if i in PROJECTS]
    if ids and not members:
        raise HTTPException(400, "选中的项目都不存在")
    gid = uuid.uuid4().hex[:8]
    name = sanitize_project_name(raw)
    REGISTRY.setdefault("groups", []).append(
        {"id": gid, "name": name, "created_at": now_str()})
    member_ids = set()
    for st in members:
        st["group"] = gid
        write_project(st)
        member_ids.add(st["id"])
    for entry in REGISTRY["items"]:
        if entry.get("id") in member_ids:
            entry["group"] = gid
    save_registry()
    return {"id": gid, "name": name, "count": len(members)}


def find_group(gid: str) -> Optional[dict]:
    for g in REGISTRY.get("groups", []):
        if g.get("id") == gid:
            return g
    return None


@app.get("/api/groups/{gid}")
async def get_group(gid: str):
    if gid == "ungrouped":
        items = [project_item(s) for s in
                 sorted(PROJECTS.values(), key=lambda x: x.get("created_at", ""), reverse=True)
                 if not (s.get("group") or "")]
        return {"id": "ungrouped", "name": "未分类", "created_at": "", "items": items}
    group = find_group(gid)
    if not group:
        raise HTTPException(404, "文件夹不存在")
    items = [project_item(s) for s in
             sorted(PROJECTS.values(), key=lambda x: x.get("created_at", ""), reverse=True)
             if (s.get("group") or "") == gid]
    return {**group, "items": items}


@app.patch("/api/groups/{gid}")
async def rename_group(gid: str, payload: dict):
    group = find_group(gid)
    if not group:
        raise HTTPException(404, "工作空间不存在")
    raw = (payload.get("name") or "").strip()
    if not raw:
        raise HTTPException(400, "先写工作空间名字")
    group["name"] = sanitize_project_name(raw)
    save_registry()
    return {"id": gid, "name": group["name"]}


@app.delete("/api/groups/{gid}")
async def dissolve_group(gid: str):
    """解散文件夹：里面的项目全部回到首页，项目本身不删。"""
    group = find_group(gid)
    if not group:
        raise HTTPException(404, "文件夹不存在")
    for st in PROJECTS.values():
        if (st.get("group") or "") == gid:
            st["group"] = ""
            write_project(st)
    for entry in REGISTRY["items"]:
        if entry.get("group") == gid:
            entry["group"] = ""
    REGISTRY["groups"] = [g for g in REGISTRY.get("groups", []) if g.get("id") != gid]
    save_registry()
    return {"ok": True}


@app.post("/api/workflows")
async def create_project(payload: dict):
    raw_name = (payload.get("name") or "").strip()
    wtype = payload.get("type") or "video"
    if not raw_name:
        raise HTTPException(400, "项目名字不能为空")
    if wtype not in {"video", "image"}:
        raise HTTPException(400, "类型只能是 video 或 image")
    group = (payload.get("group") or "").strip()
    if group and not find_group(group):
        raise HTTPException(400, "工作空间不存在")
    try:
        root = root_dir()
    except RuntimeError as e:
        raise HTTPException(400, str(e))

    name = sanitize_project_name(raw_name)
    target, final_name = unique_project_dir(root, name)
    try:
        for sub in PROJECT_FOLDERS:
            (target / sub).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(400, f"创建项目文件夹失败：{e}")

    state = {
        "id": next_project_id(),
        "name": final_name,
        "type": wtype,
        "dir": str(target),
        "instruction": "",
        "instruction_file": "",
        "extra_note": "",
        "assets": [],
        "knowledge": [],
        "product_image": None,
        "product_order": 1,
        "shoot": payload.get("shoot") or "none",
        "views": [],
        "views_order": 2,
        "audio": None,
        "audio_order": 3,
        "ref_images": [],
        "running": False,
        "created_at": now_str(),
        "group": group,
    }
    write_project(state)
    register_project(state)
    return {"id": state["id"], "name": final_name, "dir": str(target), "renamed": final_name != raw_name}


@app.get("/api/workflows/{wid}")
async def get_project(wid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    return wf_public(state)


@app.patch("/api/workflows/{wid}")
async def update_project(wid: str, payload: dict):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")

    if "name" in payload:
        if state.get("running"):
            raise HTTPException(400, "项目正在运行，不能改名")
        raw = (payload.get("name") or "").strip()
        if not raw:
            raise HTTPException(400, "名字不能为空")
        new_name = sanitize_project_name(raw)
        if new_name != state["name"]:
            old_dir = Path(state["dir"])
            root = old_dir.parent
            _, final_name = unique_project_dir(root, new_name)
            new_dir = root / final_name
            try:
                old_dir.rename(new_dir)
            except OSError as e:
                raise HTTPException(400, f"改名失败：{e}（可能文件被占用）")
            state["name"] = final_name
            state["dir"] = str(new_dir)
            for e in REGISTRY["items"]:
                if e["id"] == wid:
                    e["name"] = final_name
                    e["dir"] = str(new_dir)
            save_registry()

    if "instruction" in payload:
        new_instruction = payload.get("instruction") or ""
        if new_instruction != (state.get("instruction") or ""):
            state["instruction"] = new_instruction
            record_instruction(state, new_instruction, state.get("instruction_file", ""))

    if "extra_note" in payload:
        state["extra_note"] = payload.get("extra_note") or ""

    write_project(state)
    return {"ok": True, "name": state["name"], "dir": state["dir"]}


def decode_doc_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def docx_doc_text(raw: bytes) -> str:
    """从 docx 里按段落抽文字；表格的每个单元格会各占一行，便于后面识别。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="ignore")
    except Exception:
        return ""
    lines = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S):
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, flags=re.S)
        lines.append(html.unescape("".join(texts)))
    return "\n".join(lines)


@app.post("/api/workflows/{wid}/instruction-file")
async def upload_instruction_file(wid: str, file: UploadFile = File(...)):
    """上传指令文档（txt / md / docx），正文存进指令区。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state.get("running"):
        raise HTTPException(400, "项目正在运行，不能更换指令文档")
    name = file.filename or "指令.md"
    low = name.lower()
    if not low.endswith((".txt", ".md", ".markdown", ".docx")):
        raise HTTPException(400, "只支持 txt / md / docx 文档")
    raw = await file.read()
    text = (docx_doc_text(raw) if low.endswith(".docx") else decode_doc_bytes(raw)).strip()
    if not text:
        raise HTTPException(400, "文档是空的，或没能读出文字")
    state["instruction"] = text
    state["instruction_file"] = name
    record_instruction(state, text, name)
    write_project(state)
    return {"ok": True, "filename": name, "chars": len(text)}


@app.get("/api/workflows/{wid}/instruction-history")
async def list_instruction_history(wid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    items = [
        {
            "index": i,
            "at": h.get("at", "") or "",
            "filename": h.get("filename", "") or "",
            "chars": int(h.get("chars") or len(h.get("text") or "")),
            "text": h.get("text") or "",
        }
        for i, h in enumerate(instruction_history(state))
    ]
    return {"items": items}


@app.post("/api/workflows/{wid}/instruction-history/restore")
async def restore_instruction(wid: str, payload: dict):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state.get("running"):
        raise HTTPException(400, "项目正在运行，不能回退指令")
    try:
        index = int(payload.get("index"))
    except (TypeError, ValueError):
        raise HTTPException(400, "要回退的版本不对")
    history = instruction_history(state)
    if index < 0 or index >= len(history):
        raise HTTPException(404, "这条历史指令不存在")
    item = history[index]
    text = item.get("text") or ""
    state["instruction"] = text
    state["instruction_file"] = item.get("filename") or ""
    record_instruction(state, text, state["instruction_file"])
    write_project(state)
    return {"ok": True, "filename": state["instruction_file"], "chars": len(text)}


@app.delete("/api/workflows/{wid}")
async def delete_project(wid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state.get("running"):
        raise HTTPException(400, "项目正在运行，不能删除")
    REGISTRY["items"] = [e for e in REGISTRY["items"] if e["id"] != wid]
    save_registry()
    PROJECTS.pop(wid, None)
    return {"ok": True, "dir": state["dir"]}


# ---------------------------------------------------------------- 回收站：删掉的项目可以找回
# 删除只移出索引，磁盘文件夹原样保留；这里扫根目录，把没登记的项目列出来供恢复。

def trash_items() -> list[dict]:
    try:
        root = root_dir()
    except RuntimeError:
        return []
    known = {str(Path(e["dir"]).resolve()).lower() for e in REGISTRY["items"]}
    items = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or str(d.resolve()).lower() in known:
            continue
        if not (d / FILE_STATE).exists():
            continue
        data = read_json(d / FILE_STATE, {}) or {}
        assets = data.get("assets") or []
        items.append({
            "dir": str(d),
            "name": data.get("name") or d.name,
            "type": data.get("type") or "video",
            "created_at": data.get("created_at") or "",
            "modified_at": datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            "assets": len(assets),
            "done": sum(1 for a in assets if a.get("status") == "done"),
        })
    items.sort(key=lambda x: x["modified_at"], reverse=True)
    return items


@app.get("/api/trash")
async def get_trash():
    return {"items": trash_items()}


@app.post("/api/trash/restore")
async def restore_project(payload: dict):
    raw = (payload.get("dir") or "").strip()
    if not raw:
        raise HTTPException(400, "没收到项目路径")
    target = Path(raw).resolve()
    root = root_dir().resolve()
    if root not in target.parents or not (target / FILE_STATE).exists():
        raise HTTPException(400, "这个文件夹不在存放位置里，或者不是项目")
    if any(str(Path(e["dir"]).resolve()).lower() == str(target).lower() for e in REGISTRY["items"]):
        raise HTTPException(400, "这个项目已经在列表里了")
    data = read_json(target / FILE_STATE, {}) or {}
    entry = {
        "id": next_project_id(),
        "name": data.get("name") or target.name,
        "dir": str(target),
        "type": data.get("type") or "video",
        "created_at": data.get("created_at") or now_str(),
    }
    REGISTRY["items"].append(entry)
    save_registry()
    state = read_project(entry)
    PROJECTS[entry["id"]] = state
    write_project(state)
    return {"ok": True, "id": entry["id"], "name": entry["name"]}


# ---------------------------------------------------------------- 接口：素材

@app.patch("/api/workflows/{wid}/shoot")
async def update_shoot(wid: str, payload: dict):
    """随时切换有人出镜 / 无人出镜，不用重建项目。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state["type"] != "video":
        raise HTTPException(400, "只有视频项目才有出镜方式")
    if state.get("fission"):
        raise HTTPException(400, "视频裂变项目固定用打码视频上传即创，不能切换出镜方式")
    state["shoot"] = "person" if (payload.get("shoot") or "none") == "person" else "none"
    write_project(state)
    return {"ok": True, "shoot": state["shoot"]}


@app.post("/api/workflows/{wid}/assets")
async def upload_assets(wid: str, files: list[UploadFile] = File(...),
                        maskeds: Optional[list[UploadFile]] = File(None)):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    allow = VIDEO_EXTS if state["type"] == "video" else IMAGE_EXTS
    assets_dir = safe_sub_dir(wid, F_ASSETS)
    masked_dir = safe_sub_dir(wid, F_MASKED) if state.get("shoot") == "person" else None

    if state.get("shoot") == "person":
        maskeds = [m for m in (maskeds or []) if m and m.filename]
        if not maskeds or len(maskeds) != len(files):
            raise HTTPException(400, "有人出镜要成对上传：原视频和打码视频数量要一样，一条对一条")

    added, skipped = [], []
    for idx, up in enumerate(files):
        ext = Path(up.filename or "").suffix.lower()
        if ext not in allow:
            skipped.append(up.filename)
            continue
        aid = uuid.uuid4().hex[:12]
        disk_name = f"{aid}{ext}"
        content = await up.read()
        (assets_dir / disk_name).write_bytes(content)
        masked_name = ""
        if masked_dir is not None:
            masked_up = maskeds[idx]
            masked_name = f"{aid}{Path(masked_up.filename or '').suffix.lower()}"
            (masked_dir / masked_name).write_bytes(await masked_up.read())
        state["assets"].append({
            "id": aid,
            "original_name": up.filename,
            "disk_name": disk_name,
            "masked_name": masked_name,
            "masked_original_name": maskeds[idx].filename if masked_dir is not None else "",
            "short_name": "",
            "ai_name": "",
            "status": "pending",
            "step": "待处理",
            "prompt": "",
            "error": "",
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "size": len(content),
            "created_at": now_str(),
            "submit_status": SUBMIT_PENDING,
            "submit_error": "",
            "submit_at": "",
            "submit_task": "",
            "submit_shot": "",
            "trial_shot": "",
            "trial_error": "",
        })
        added.append(aid)
    write_project(state)

    if skipped and not added:
        kind = "视频" if state["type"] == "video" else "图片"
        raise HTTPException(400, f"这些文件类型不支持（只收{kind}）：{', '.join(skipped)}")
    return {"added": added, "skipped": skipped}


@app.delete("/api/workflows/{wid}/assets/{aid}")
async def delete_asset(wid: str, aid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    asset = find_asset(state, aid)
    if not asset:
        raise HTTPException(404, "素材不存在")
    if asset.get("status") in {"uploading", "naming", "renaming", "prompting"}:
        raise HTTPException(400, "这个素材正在处理，等它跑完再删")
    assets_dir = safe_sub_dir(wid, F_ASSETS)
    # 视频裂变项目里多条素材共用同一个参考视频，删一条不能把文件删掉
    still_used = any(a["id"] != aid and a.get("disk_name") == asset.get("disk_name")
                     for a in state["assets"])
    if not still_used:
        (assets_dir / asset["disk_name"]).unlink(missing_ok=True)
    if asset.get("masked_name"):
        # 裂变项目里多条素材共用同一个打码视频，确认没别人在用才删
        masked_still_used = any(a["id"] != aid and a.get("masked_name") == asset.get("masked_name")
                                for a in state["assets"])
        if not masked_still_used:
            (Path(state["dir"]) / F_MASKED / asset["masked_name"]).unlink(missing_ok=True)
    stem = Path(asset.get("short_name") or "").stem
    if stem:
        (Path(state["dir"]) / F_PROMPTS / f"{stem}.txt").unlink(missing_ok=True)
    state["assets"] = [a for a in state["assets"] if a["id"] != aid]
    write_project(state)
    return {"ok": True}


@app.patch("/api/workflows/{wid}/assets/{aid}")
async def update_asset(wid: str, aid: str, payload: dict):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    asset = find_asset(state, aid)
    if not asset:
        raise HTTPException(404, "素材不存在")
    if "prompt" in payload:
        asset["prompt"] = payload.get("prompt") or ""
    write_project(state)
    return {"ok": True}


@app.post("/api/workflows/{wid}/assets/{aid}/replace-video")
async def replace_asset_video(wid: str, aid: str,
                              file: UploadFile = File(...),
                              masked: Optional[UploadFile] = File(None)):
    """把失败条目的视频换成改小后的文件；换完自动退回待提交。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state["type"] != "video":
        raise HTTPException(400, "只有视频工作流能替换视频")
    asset = find_asset(state, aid)
    if not asset:
        raise HTTPException(404, "素材不存在")
    if asset.get("submit_status") == SUBMIT_RUNNING_STATUS:
        raise HTTPException(400, "这条正在提交，不能替换")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, "只收视频文件")
    person = (state.get("shoot") or "none") == "person"
    if person and not (masked and masked.filename):
        raise HTTPException(400, "有人出镜要同时替换打码视频")

    assets_dir = safe_sub_dir(wid, F_ASSETS)
    new_name = f"{uuid.uuid4().hex[:12]}{ext}"
    content = await file.read()
    (assets_dir / new_name).write_bytes(content)

    old_name = asset.get("disk_name") or ""
    asset["disk_name"] = new_name
    asset["original_name"] = file.filename or asset.get("original_name") or ""
    asset["size"] = len(content)
    # 换了文件就不再是原来那条失败的素材了，旧的另存记录也清掉
    asset["failed_file"] = ""

    if person:
        mext = Path(masked.filename or "").suffix.lower()
        if mext not in VIDEO_EXTS:
            raise HTTPException(400, "打码视频格式不支持")
        masked_dir = safe_sub_dir(wid, F_MASKED)
        new_masked = f"{uuid.uuid4().hex[:12]}{mext}"
        (masked_dir / new_masked).write_bytes(await masked.read())
        old_masked = asset.get("masked_name") or ""
        asset["masked_name"] = new_masked
        asset["masked_original_name"] = masked.filename or ""
        if old_masked and not any(a["id"] != aid and a.get("masked_name") == old_masked
                                  for a in state["assets"]):
            (masked_dir / old_masked).unlink(missing_ok=True)

    # 裂变项目里多条共用同一个视频文件，确认没别人在用才删旧的
    if old_name and not any(a["id"] != aid and a.get("disk_name") == old_name for a in state["assets"]):
        (assets_dir / old_name).unlink(missing_ok=True)

    reset_submit_fields(asset)
    write_project(state)
    return {"ok": True, "size": asset["size"]}


# ---------------------------------------------------------------- 接口：知识库 / 产品图

@app.post("/api/workflows/{wid}/knowledge")
async def upload_knowledge(wid: str, files: list[UploadFile] = File(...)):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    kdir = safe_sub_dir(wid, F_KNOWLEDGE)
    added = []
    for up in files:
        ext = Path(up.filename or "").suffix.lower()
        if ext not in {".txt", ".md"}:
            raise HTTPException(400, f"{up.filename} 不是 txt / md，知识库只收这两种")
        raw = await up.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk", errors="ignore")
        kid = uuid.uuid4().hex[:12]
        fname = f"{kid}{ext}"
        (kdir / fname).write_text(text, encoding="utf-8")
        state["knowledge"].append({
            "id": kid,
            "filename": up.filename,
            "file": fname,
            "chars": len(text),
        })
        added.append(kid)
    write_project(state)
    return {"added": added}


@app.delete("/api/workflows/{wid}/knowledge/{kid}")
async def delete_knowledge(wid: str, kid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    item = next((k for k in state["knowledge"] if k["id"] == kid), None)
    if not item:
        raise HTTPException(404, "知识库文件不存在")
    (safe_sub_dir(wid, F_KNOWLEDGE) / item["file"]).unlink(missing_ok=True)
    state["knowledge"] = [k for k in state["knowledge"] if k["id"] != kid]
    write_project(state)
    return {"ok": True}


@app.post("/api/workflows/{wid}/product-image")
async def upload_product_image(wid: str, file: UploadFile = File(...)):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in IMAGE_EXTS:
        raise HTTPException(400, "产品图只支持 jpg / png / webp 等图片")
    pdir = safe_sub_dir(wid, F_PRODUCT)
    for old in pdir.iterdir():
        if old.is_file():
            old.unlink(missing_ok=True)
    fname = f"product{ext}"
    (pdir / fname).write_bytes(await file.read())
    state["product_image"] = {"filename": file.filename, "file": fname}
    write_project(state)
    return {"ok": True, "filename": file.filename}


@app.delete("/api/workflows/{wid}/product-image")
async def delete_product_image(wid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    pdir = safe_sub_dir(wid, F_PRODUCT)
    for old in pdir.iterdir():
        if old.is_file():
            old.unlink(missing_ok=True)
    state["product_image"] = None
    write_project(state)
    return {"ok": True}


@app.get("/api/workflows/{wid}/product-image")
async def get_product_image(wid: str):
    state = PROJECTS.get(wid)
    if not state or not state.get("product_image"):
        raise HTTPException(404, "没有产品图")
    p = safe_sub_dir(wid, F_PRODUCT) / state["product_image"]["file"]
    if not p.exists():
        raise HTTPException(404, "产品图文件不见了")
    return FileResponse(p)


@app.post("/api/workflows/{wid}/audio")
async def upload_audio(wid: str, file: UploadFile = File(...)):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in AUDIO_EXTS:
        raise HTTPException(400, "音频只支持 mp3 / wav / m4a 等格式")
    adir = safe_sub_dir(wid, F_AUDIO)
    for old in adir.iterdir():
        if old.is_file():
            old.unlink(missing_ok=True)
    fname = f"audio{ext}"
    (adir / fname).write_bytes(await file.read())
    state["audio"] = {"filename": file.filename, "file": fname}
    write_project(state)
    return {"ok": True, "filename": file.filename}


@app.delete("/api/workflows/{wid}/audio")
async def delete_audio(wid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    adir = safe_sub_dir(wid, F_AUDIO)
    for old in adir.iterdir():
        if old.is_file():
            old.unlink(missing_ok=True)
    state["audio"] = None
    write_project(state)
    return {"ok": True}


@app.get("/api/workflows/{wid}/audio")
async def get_audio(wid: str):
    state = PROJECTS.get(wid)
    if not state or not state.get("audio"):
        raise HTTPException(404, "没有音频")
    p = safe_sub_dir(wid, F_AUDIO) / state["audio"]["file"]
    if not p.exists():
        raise HTTPException(404, "音频文件不见了")
    return FileResponse(p)


@app.patch("/api/workflows/{wid}/image-orders")
async def update_image_orders(wid: str, payload: dict):
    """设置产品图 / 人物三视图 / 音频 的编号。参考图的编号在各自的 ref-images 接口里改。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    try:
        if "product_order" in payload:
            state["product_order"] = max(1, int(payload.get("product_order") or 1))
        if "views_order" in payload:
            state["views_order"] = max(1, int(payload.get("views_order") or 2))
        if "audio_order" in payload:
            state["audio_order"] = max(1, int(payload.get("audio_order") or 3))
    except (TypeError, ValueError):
        raise HTTPException(400, "编号要是数字")
    write_project(state)
    return {"ok": True, "product_order": state.get("product_order", 1),
            "views_order": state.get("views_order", 2),
            "audio_order": state.get("audio_order", 3)}


@app.post("/api/workflows/{wid}/ref-images")
async def upload_ref_images(wid: str, files: list[UploadFile] = File(...)):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    rdir = safe_sub_dir(wid, F_REF)
    added = []
    next_order = max([int(r.get("order") or 0) for r in state.get("ref_images", [])], default=0) + 1
    for file in files:
        ext = Path(file.filename or "").suffix.lower()
        if ext not in IMAGE_EXTS and ext not in VIDEO_EXTS:
            continue
        rid = uuid.uuid4().hex[:8]
        fname = f"ref_{rid}{ext}"
        (rdir / fname).write_bytes(await file.read())
        item = {"id": rid, "filename": file.filename or fname, "file": fname,
                "note": "", "order": next_order,
                "kind": "video" if ext in VIDEO_EXTS else "image"}
        next_order += 1
        state.setdefault("ref_images", []).append(item)
        added.append(item)
    if not added:
        raise HTTPException(400, "没收到文件，只支持图片或视频")
    write_project(state)
    return {"ok": True, "added": added, "ref_images": state["ref_images"]}


@app.patch("/api/workflows/{wid}/ref-images/{rid}")
async def update_ref_note(wid: str, rid: str, payload: dict):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    item = next((r for r in state.get("ref_images", []) if r.get("id") == rid), None)
    if not item:
        raise HTTPException(404, "参考图不存在")
    if "note" in payload:
        item["note"] = (payload.get("note") or "").strip()
    if "order" in payload:
        try:
            item["order"] = max(1, int(payload.get("order") or 1))
        except (TypeError, ValueError):
            raise HTTPException(400, "编号要是数字")
    write_project(state)
    return {"ok": True, "note": item.get("note", ""), "order": item.get("order", 1)}


@app.delete("/api/workflows/{wid}/ref-images/{rid}")
async def delete_ref_image(wid: str, rid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    item = next((r for r in state.get("ref_images", []) if r.get("id") == rid), None)
    if not item:
        raise HTTPException(404, "参考图不存在")
    (safe_sub_dir(wid, F_REF) / item["file"]).unlink(missing_ok=True)
    state["ref_images"] = [r for r in state["ref_images"] if r.get("id") != rid]
    write_project(state)
    return {"ok": True}


@app.get("/api/workflows/{wid}/ref-images/{fname}")
async def get_ref_image(wid: str, fname: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    p = safe_sub_dir(wid, F_REF) / Path(fname).name
    if not p.exists():
        raise HTTPException(404, "参考图文件不见了")
    return FileResponse(p)


@app.post("/api/workflows/{wid}/views")
async def upload_views(wid: str, files: list[UploadFile] = File(...)):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    vdir = safe_sub_dir(wid, F_VIEWS)
    added = []
    for file in files:
        ext = Path(file.filename or "").suffix.lower()
        if ext not in IMAGE_EXTS:
            continue
        fname = f"{uuid.uuid4().hex[:8]}{ext}"
        (vdir / fname).write_bytes(await file.read())
        added.append({"filename": file.filename or fname, "file": fname})
    if not added:
        raise HTTPException(400, "没收到图片，只支持 jpg / png / webp")
    state.setdefault("views", []).extend(added)
    write_project(state)
    return {"ok": True, "added": len(added), "views": state["views"]}


@app.delete("/api/workflows/{wid}/views/{name}")
async def delete_view(wid: str, name: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    target = next((v for v in state.get("views", []) if v.get("file") == name), None)
    if not target:
        raise HTTPException(404, "没有这张三视图")
    state["views"].remove(target)
    (safe_sub_dir(wid, F_VIEWS) / name).unlink(missing_ok=True)
    write_project(state)
    return {"ok": True}


@app.get("/api/workflows/{wid}/views/{name}")
async def get_view(wid: str, name: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    p = safe_sub_dir(wid, F_VIEWS) / name
    if not p.exists():
        raise HTTPException(404, "图片不见了")
    return FileResponse(p)


@app.post("/api/workflows/{wid}/submit")
async def submit_project(wid: str, payload: Optional[dict] = None):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    payload = payload or {}
    trial = bool(payload.get("trial"))
    if trial and SUBMIT_RUNNING:
        raise HTTPException(400, "正在提交中，等这一轮结束再试运行")
    if state.get("running"):
        raise HTTPException(400, "第一步还在生成提示词，等它跑完再提交")

    try:
        limit = int(payload.get("limit") or 0)
    except (TypeError, ValueError):
        limit = 0
    ids = payload.get("ids") or []
    if not isinstance(ids, list):
        ids = []
    n = enqueue_eligible(state, trial=trial, limit=limit,
                         ids=[str(x) for x in ids] if ids else None)
    if not n:
        raise HTTPException(400, "没有可提交的条目（要第一步已完成、有提示词、状态是待提交）")
    return {"ok": True, "queued": n, "trial": trial, "running": True}


@app.post("/api/submit/stop")
async def stop_submit():
    global SUBMIT_STOP, SUBMIT_PAUSED
    cleared = len(SUBMIT_QUEUE)
    SUBMIT_QUEUE.clear()
    if SUBMIT_RUNNING:
        SUBMIT_STOP = True
        SUBMIT_PAUSED = "正在提交的这一条会走完，后面的已取消。"
    else:
        SUBMIT_STOP = False
        SUBMIT_PAUSED = "已停止。"
    return {"ok": True, "cleared": cleared}


@app.post("/api/workflows/{wid}/assets/{aid}/reset-submit")
async def reset_submit(wid: str, aid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    asset = find_asset(state, aid)
    if not asset:
        raise HTTPException(404, "素材不存在")
    if asset.get("submit_status") == SUBMIT_RUNNING_STATUS:
        raise HTTPException(400, "这条正在提交，不能重置")
    asset["submit_status"] = SUBMIT_PENDING
    asset["submit_error"] = ""
    asset["trial_error"] = ""
    asset["submit_task"] = ""
    asset["submit_at"] = ""
    asset["submit_shot"] = ""
    write_project(state)
    return {"ok": True}


@app.post("/api/workflows/{wid}/reset-submit-all")
async def reset_submit_all(wid: str, payload: Optional[dict] = None):
    """把所有没在提交中的条目退回待提交，方便重新生成视频。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    ids = [str(x) for x in ((payload or {}).get("ids") or [])]
    wanted = set(ids)
    n = 0
    for a in state.get("assets", []):
        if a.get("submit_status") == SUBMIT_RUNNING_STATUS:
            continue
        if wanted and a.get("id") not in wanted:
            continue
        reset_submit_fields(a)
        n += 1
    write_project(state)
    return {"ok": True, "cleared": n}


@app.get("/api/workflows/{wid}/shot/{name}")
async def get_shot(wid: str, name: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(400, "文件名不合法")
    base = (Path(state["dir"]) / F_RESULTS / SHOT_SUB).resolve()
    target = (base / name).resolve()
    if base not in target.parents or not target.exists():
        raise HTTPException(404, "截图不存在")
    return FileResponse(target)


# ---------------------------------------------------------------- 接口：打开文件夹 / 运行

@app.post("/api/workflows/{wid}/open-folder")
async def open_folder(wid: str, payload: Optional[dict] = None):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    sub = ((payload or {}).get("sub") or "").strip()
    target = safe_sub_dir(wid, sub) if sub in PROJECT_FOLDERS else Path(state["dir"])
    try:
        await asyncio.to_thread(os.startfile, str(target))
    except AttributeError:
        raise HTTPException(400, "当前系统不支持直接打开文件夹")
    except Exception as e:
        raise HTTPException(500, f"打开文件夹失败：{e}")
    return {"ok": True, "path": str(target)}


@app.post("/api/workflows/{wid}/run")
async def run(wid: str):
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state.get("running"):
        raise HTTPException(400, "这个项目正在运行")
    if state.get("fission"):
        raise HTTPException(400, "视频裂变项目不支持整体重跑，请对单条点「重新生成」")
    if not (state.get("instruction") or "").strip():
        raise HTTPException(400, "指令区是空的，先写指令再运行")
    pending = [a for a in state.get("assets", []) if a.get("status") != "done"]
    if not pending:
        raise HTTPException(400, "没有待处理的素材（或已全部完成）")
    if not (CONFIG.get("api_key") or "").strip() or not (CONFIG.get("model") or "").strip():
        raise HTTPException(400, "先点右上角「设置」，填好 API Key 和模型 ID")

    for a in pending:
        if a["status"] == "failed":
            a["status"] = "pending"
            a["error"] = ""
            a["step"] = "待处理"
    write_project(state)
    RUNNING[wid] = asyncio.create_task(run_project(wid))
    return {"ok": True}


def reset_submit_fields(a: dict) -> None:
    """提示词变了就作废旧提交记录，让这条能重新提交。"""
    a["submit_status"] = SUBMIT_PENDING
    a["submit_error"] = ""
    a["submit_task"] = ""
    a["submit_at"] = ""
    a["submit_shot"] = ""
    a["trial_error"] = ""
    a["trial_shot"] = ""
    a["submit_step"] = ""


@app.post("/api/workflows/{wid}/regen")
async def regen_all(wid: str):
    """把整个项目的第一步全部重做（重新起名 + 重新生成提示词）。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state.get("running"):
        raise HTTPException(400, "这个项目正在运行")
    if not (state.get("instruction") or "").strip():
        raise HTTPException(400, "指令区是空的，先写指令再运行")
    assets = state.get("assets", [])
    if not assets:
        raise HTTPException(400, "还没有素材")
    if not (CONFIG.get("api_key") or "").strip() or not (CONFIG.get("model") or "").strip():
        raise HTTPException(400, "先点右上角「设置」，填好 API Key 和模型 ID")

    for a in assets:
        a["status"] = "pending"
        a["error"] = ""
        a["step"] = "待处理"
        reset_submit_fields(a)
    write_project(state)
    RUNNING[wid] = asyncio.create_task(run_project(wid, keep_name=True))
    return {"ok": True, "count": len(assets)}


@app.post("/api/workflows/{wid}/assets/regen-batch")
async def regen_batch(wid: str, payload: Optional[dict] = None):
    """只重新生成选中的几条的提示词，按顺序跑。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state.get("running"):
        raise HTTPException(400, "这个项目正在运行，等它跑完再重生成")
    ids = [str(x) for x in ((payload or {}).get("ids") or [])]
    picked = [a for a in state.get("assets", []) if a.get("id") in ids]
    if not picked:
        raise HTTPException(400, "没选中任何素材")
    if not (state.get("instruction") or "").strip():
        raise HTTPException(400, "指令区是空的，先写指令再运行")
    if not (CONFIG.get("api_key") or "").strip() or not (CONFIG.get("model") or "").strip():
        raise HTTPException(400, "先点右上角「设置」，填好 API Key 和模型 ID")

    order = {a["id"]: i for i, a in enumerate(state["assets"])}
    picked.sort(key=lambda a: order[a["id"]])
    for a in picked:
        a["status"] = "pending"
        a["error"] = ""
        a["step"] = "待处理"
        reset_submit_fields(a)
    write_project(state)

    async def _run() -> None:
        state["running"] = True
        write_project(state)
        try:
            for a in picked:
                try:
                    await process_asset(state, a, order[a["id"]] + 1, keep_name=True)
                except Exception as e:
                    a["status"] = "failed"
                    a["error"] = err_text(e)
                    a["step"] = "失败"
                    write_project(state)
        finally:
            state["running"] = False
            write_project(state)
            RUNNING.pop(wid, None)

    RUNNING[wid] = asyncio.create_task(_run())
    return {"ok": True, "count": len(picked)}


@app.post("/api/workflows/{wid}/assets/{aid}/regen")
async def regen_one(wid: str, aid: str):
    """只重新生成这一条的提示词。"""
    state = PROJECTS.get(wid)
    if not state:
        raise HTTPException(404, "项目不存在")
    if state.get("running"):
        raise HTTPException(400, "这个项目正在运行，等它跑完再单独重生成")
    asset = find_asset(state, aid)
    if not asset:
        raise HTTPException(404, "素材不存在")
    if not (state.get("instruction") or "").strip():
        raise HTTPException(400, "指令区是空的，先写指令再运行")
    if not (CONFIG.get("api_key") or "").strip() or not (CONFIG.get("model") or "").strip():
        raise HTTPException(400, "先点右上角「设置」，填好 API Key 和模型 ID")

    asset["status"] = "pending"
    asset["error"] = ""
    asset["step"] = "待处理"
    reset_submit_fields(asset)
    write_project(state)
    seq = state["assets"].index(asset) + 1

    async def _one() -> None:
        state["running"] = True
        write_project(state)
        try:
            await process_asset(state, asset, seq, keep_name=True)
        except Exception as e:
            asset["status"] = "failed"
            asset["error"] = err_text(e)
            asset["step"] = "失败"
            write_project(state)
        finally:
            state["running"] = False
            write_project(state)
            RUNNING.pop(wid, None)

    RUNNING[wid] = asyncio.create_task(_one())
    return {"ok": True}

@app.middleware("http")
async def no_cache_static(request, call_next):
    """页面和前端文件每次都用最新的，避免改完代码浏览器还跑旧版本。"""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static"):
        response.headers["Cache-Control"] = "no-store"
    return response


# ---------------------------------------------------------------- 静态页面

@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


def _port_open(port: int, timeout: float = 0.15) -> bool:
    """用 socket 快速判断端口是否在监听，避免对没监听的端口发 HTTP 请求（慢）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            return s.connect_ex(("127.0.0.1", port)) == 0
    except Exception:
        return False


def pick_port(start: int = 8000) -> int:
    for port in range(start, start + 30):
        if not _port_open(port):
            return port
    return start


def find_running() -> Optional[int]:
    for port in range(8000, 8011):
        if not _port_open(port):
            continue
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/api/config", timeout=1.0)
            if r.status_code == 200 and "has_key" in (r.json() or {}):
                return port
        except Exception:
            continue
    return None


def main():
    # 用 pythonw 启动时没有控制台，print/stderr 会报 NoneType，这里兜一下
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    running = find_running()
    if running:
        print(f"\n  程序已经在运行：http://127.0.0.1:{running}\n  这个窗口可以关掉。\n")
        return

    port = pick_port()
    url = f"http://127.0.0.1:{port}"
    print(f"\n  AI 广告批量工坊已启动：{url}\n  关闭这个窗口即停止服务。\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
