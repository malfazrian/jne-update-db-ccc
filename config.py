import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _to_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _to_int(value: str | None, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _load_json_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"Config file must contain a JSON object: {path}")
    return data


def _cfg_value(env_name: str, json_cfg: dict[str, Any], json_key: str, default: Any = None) -> Any:
    env_val = os.getenv(env_name)
    if env_val not in (None, ""):
        return env_val
    if json_key in json_cfg and json_cfg[json_key] not in (None, ""):
        return json_cfg[json_key]
    return default


def _cfg_required(env_name: str, json_cfg: dict[str, Any], json_key: str) -> str:
    value = _cfg_value(env_name, json_cfg, json_key)
    if value in (None, ""):
        raise ValueError(
            f"Missing required config value for {json_key}. "
            f"Set environment variable {env_name} or define '{json_key}' in config.json."
        )
    return str(value)


@dataclass(frozen=True)
class AppConfig:
    table_reference: str
    status_pod_excel_path: str
    posisi_file: str
    hub_file: str
    input_base_path: str
    input_months: int
    chunk_size: int
    step1_max_workers: int
    archive_retention_days: int
    log_retention_days: int
    apex_hosts: list[str]
    apex_username: str
    apex_password: str
    apex_headless: bool
    apex_max_report_age_minutes: int
    apex_per_file_download_timeout_minutes: int
    rt_refresh_enabled: bool
    rt_parquet_dir: str
    rt_ingestion_script: str
    rt_ingestion_python: str


def load_app_config() -> AppConfig:
    base_dir = Path(__file__).resolve().parent
    config_path = Path(
        os.getenv("BOT_CONFIG_FILE", str(base_dir / "config.json"))
    ).resolve()
    json_cfg = _load_json_config(config_path)

    hosts_raw = _cfg_value("BOT_APEX_HOSTS", json_cfg, "apex_hosts", "")
    if isinstance(hosts_raw, list):
        hosts = [str(h).strip() for h in hosts_raw if str(h).strip()]
    else:
        hosts = [h.strip() for h in str(hosts_raw).split(",") if h.strip()]

    if not hosts:
        raise ValueError(
            "Missing APEX hosts. Set BOT_APEX_HOSTS or config key 'apex_hosts'."
        )

    return AppConfig(
        table_reference=_cfg_required("BOT_TABLE_REFERENCE", json_cfg, "table_reference"),
        status_pod_excel_path=_cfg_required("BOT_STATUS_POD_FILE", json_cfg, "status_pod_excel_path"),
        posisi_file=_cfg_required("BOT_POSISI_FILE", json_cfg, "posisi_file"),
        hub_file=_cfg_required("BOT_HUB_FILE", json_cfg, "hub_file"),
        input_base_path=_cfg_required("BOT_INPUT_BASE_PATH", json_cfg, "input_base_path"),
        input_months=_to_int(str(_cfg_value("BOT_INPUT_MONTHS", json_cfg, "input_months", 3)), 3),
        chunk_size=_to_int(str(_cfg_value("BOT_CHUNK_SIZE", json_cfg, "chunk_size", 20000)), 20000),
        step1_max_workers=_to_int(str(_cfg_value("BOT_STEP1_MAX_WORKERS", json_cfg, "step1_max_workers", 3)), 3),
        archive_retention_days=_to_int(str(_cfg_value("BOT_ARCHIVE_RETENTION_DAYS", json_cfg, "archive_retention_days", 14)), 14),
        log_retention_days=_to_int(str(_cfg_value("BOT_LOG_RETENTION_DAYS", json_cfg, "log_retention_days", 7)), 7),
        apex_hosts=hosts,
        apex_username=_cfg_required("BOT_APEX_USERNAME", json_cfg, "apex_username"),
        apex_password=_cfg_required("BOT_APEX_PASSWORD", json_cfg, "apex_password"),
        apex_headless=_to_bool(
            str(_cfg_value("BOT_APEX_HEADLESS", json_cfg, "apex_headless", "true")),
            True,
        ),
        apex_max_report_age_minutes=_to_int(
            str(_cfg_value(
                "BOT_APEX_MAX_REPORT_AGE_MINUTES", json_cfg,
                "apex_max_report_age_minutes", 75,
            )),
            75,
        ),
        apex_per_file_download_timeout_minutes=_to_int(
            str(_cfg_value(
                "BOT_APEX_PER_FILE_DOWNLOAD_TIMEOUT_MINUTES", json_cfg,
                "apex_per_file_download_timeout_minutes", 60,
            )),
            60,
        ),
        rt_refresh_enabled=_to_bool(
            str(_cfg_value("BOT_RT_REFRESH_ENABLED", json_cfg, "rt_refresh_enabled", "true")),
            True,
        ),
        rt_parquet_dir=str(_cfg_value(
            "BOT_RT_PARQUET_DIR", json_cfg, "rt_parquet_dir", r"D:\RYAN\parquet_rt_db"
        )),
        rt_ingestion_script=str(_cfg_value(
            "BOT_RT_INGESTION_SCRIPT", json_cfg, "rt_ingestion_script",
            r"D:\RYAN\Python Scripts\Parquet DB\rt_to_parquet.py",
        )),
        rt_ingestion_python=str(_cfg_value(
            "BOT_RT_INGESTION_PYTHON", json_cfg, "rt_ingestion_python",
            r"D:\RYAN\Python Scripts\Parquet DB\.venv\Scripts\python.exe",
        )),
    )
