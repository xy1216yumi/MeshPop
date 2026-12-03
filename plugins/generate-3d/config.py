"""MeshPop 运行期配置。

原则：仓库里不出现任何密钥、内网/公网地址或本机路径。
真实取值放在运行环境的 env 文件里（不进 Git）：

    1. MESHPOP_ENV_FILE 指向的文件（可选，优先级最高）
    2. ~/.octop/env            （Octop 设置页写入的位置）
    3. ~/.octop/.env
    4. 插件目录上两级仓库根的 .env（本地开发时）
    5. 当前工作目录的 .env

进程环境变量（os.environ）始终覆盖以上文件中的同名键。
"""

from __future__ import annotations

import os
from pathlib import Path

_PLUGIN_DIR = Path(__file__).resolve().parent

_FALLBACK_INT = {
    "MESHPOP_POLL_INTERVAL_MIN": "3",
    "MESHPOP_POLL_INTERVAL_MAX": "6",
}


def _candidate_env_files() -> list[Path]:
    seen: list[Path] = []
    roots = [
        os.environ.get("MESHPOP_ENV_FILE"),
        str(Path.home() / ".octop" / "env"),
        str(Path.home() / ".octop" / ".env"),
        str(_PLUGIN_DIR.parents[1] / ".env"),
        str(Path.cwd() / ".env"),
    ]
    for raw in roots:
        if not raw:
            continue
        path = Path(raw).expanduser()
        if path not in seen:
            seen.append(path)
    return seen


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            out[key] = value
    return out


def _load() -> dict[str, str]:
    merged: dict[str, str] = {}
    for path in _candidate_env_files():
        merged.update(_parse_env_file(path))
    for key in list(merged):
        if os.environ.get(key):
            merged[key] = os.environ[key]
    for key in ("MESHPOP_", "OPENAI_", "DEEPSEEK_"):
        for name, value in os.environ.items():
            if name.startswith(key) and value:
                merged[name] = value
    for name, value in _FALLBACK_INT.items():
        merged.setdefault(name, value)
    return merged


ENV = _load()


def get(name: str, default: str = "") -> str:
    return ENV.get(name, default)


def require(name: str) -> str:
    value = ENV.get(name, "")
    if not value:
        raise RuntimeError(
            f"缺少配置 {name}：请在 ~/.octop/env 或 .env 中填写（参考项目根目录 .env.example）"
        )
    return value


# ---- 服务端点 -------------------------------------------------------------

def gateway_base() -> str:
    """3D 生成网关根地址，例如 http://10.0.0.5:10049（不含 /api 前缀）。"""
    return require("MESHPOP_GATEWAY_URL").rstrip("/")


def api(path: str) -> str:
    return f"{gateway_base()}/api/{path.lstrip('/')}"


def poll_bounds() -> tuple[float, float]:
    lo = float(get("MESHPOP_POLL_INTERVAL_MIN", "3"))
    hi = float(get("MESHPOP_POLL_INTERVAL_MAX", "6"))
    return min(lo, hi), max(lo, hi)


def poll_timeout_sec() -> float:
    """单次生成最长等待时间（秒）。TRELLIS 含 GLB 抽取，图生/文生全流程可达 8-10 分钟。"""
    return float(get("MESHPOP_POLL_TIMEOUT_SEC", "720"))


# ---- VLM 质量评估 ---------------------------------------------------------

def vlm_api_key() -> str:
    return require("MESHPOP_VLM_API_KEY")


def vlm_base_url() -> str:
    return get("MESHPOP_VLM_BASE_URL", "https://api.deepseek.com")


def vlm_model() -> str:
    return get("MESHPOP_VLM_MODEL", "deepseek-flash")


def vlm_timeout() -> float:
    return float(get("MESHPOP_VLM_TIMEOUT", "60"))


# ---- 自愈重试闭环 ---------------------------------------------------------

def retry_enabled() -> bool:
    return get("MESHPOP_RETRY_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


def retry_max_attempts() -> int:
    """总尝试次数（含首次）。默认 3：首跑 + 最多 2 次自愈重试。"""
    try:
        return max(1, min(5, int(get("MESHPOP_RETRY_MAX", "3"))))
    except ValueError:
        return 3


# ---- 本地工作区 ---------------------------------------------------------

def octop_home() -> Path:
    """Octop 运行数据根目录：优先 OCTOP_HOME，其次 ~/.octop（与内核保持一致）。"""
    raw = os.environ.get("OCTOP_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".octop"


def agents_root() -> Path:
    default = octop_home() / "agents"
    return Path(get("MESHPOP_AGENTS_ROOT", str(default))).expanduser()


def db_path() -> Path:
    return octop_home() / "octop.db"
